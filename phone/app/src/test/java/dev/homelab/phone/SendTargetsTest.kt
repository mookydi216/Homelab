package dev.homelab.phone

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Share-sheet target picker and the progress/success/error lines (no Android classes). */
class SendTargetsTest {
    private fun ids(kind: String, paperless: Boolean = false) =
        SendTargets.options(kind, paperless).map { it.id }

    @Test fun fileKindsOfferOnlyTargetsThatFit() {
        assertEquals(listOf("paperless", "files", "convert"), ids("doc", true))
        assertEquals(listOf("files", "convert"), ids("other", false))
        assertEquals(listOf("photos", "files", "convert"), ids("media", false))
        assertEquals(listOf("audiobook", "files", "convert"), ids("audio", false))
    }

    @Test fun textAndLinkKindsKeepTheirOwnTargets() {
        assertEquals(listOf("page", "youtube", "movie", "auto"), ids("link", true))
        assertEquals(listOf("note", "movie", "auto"), ids("text", true))
        assertEquals("Documents", SendTargets.options("doc", true).first().short)
        assertEquals("Searchable and OCR'd in Paperless", SendTargets.options("doc", true).first().detail)
    }

    @Test fun savedChoiceWinsOnlyWhenStillOffered() {
        val targets = SendTargets.options("doc", true)
        assertEquals("paperless", SendTargets.pick(targets, "paperless", false))
        assertEquals("convert", SendTargets.pick(targets, "convert", false))
        assertEquals("paperless", SendTargets.pick(targets, "youtube", false)) // stale saved choice
        assertEquals("paperless", SendTargets.pick(targets, null, false))
    }

    @Test fun movieLinkAlwaysStartsOnGetMovie() {
        val targets = SendTargets.options("link", false)
        assertEquals("movie", SendTargets.pick(targets, "page", true))
        assertEquals("page", SendTargets.pick(targets, "page", false))
        assertEquals("page", SendTargets.pick(targets, "movie", false)) // never restore Movie for an ordinary link
    }

    @Test fun progressAndResultUsePlainWordsPerTarget() {
        assertEquals("Sending 1 of 3 to Documents…", SendTargets.progress("paperless", 1, 3))
        assertEquals("Sending 2 of 5 (receipt.pdf) to photo sync…",
            SendTargets.progress("photos", 2, 5, "receipt.pdf"))
        assertEquals("Sent 3 file(s) to Documents", SendTargets.result("paperless", 3, 3, null))
        assertEquals("Sent 4 of 5 to Files — bill.pdf: offline", SendTargets.result("files", 4, 5, "bill.pdf: offline"))
        assertEquals("Couldn't send to photo sync: set up Auto-sync first",
            SendTargets.result("photos", 0, 2, "set up Auto-sync first"))
        assertEquals("Files", SendTargets.where("files"))
    }

    @Test fun workerStateMovesFromStartToStepToFinish() {
        SendProgress.state.value = null
        SendProgress.start("srv", "paperless", 2)
        assertEquals(SendState("srv", "paperless", 0, 2), SendProgress.state.value)
        SendProgress.step("srv", "paperless", 1, 2, "a.pdf")
        assertEquals("a.pdf", SendProgress.state.value?.current)
        assertEquals(false, SendProgress.state.value?.finished)
        SendProgress.finish("srv", "paperless", 1, 2, "b.pdf: offline")
        val end = SendProgress.state.value!!
        assertTrue(end.finished)
        assertEquals(1, end.done)
        assertEquals("b.pdf: offline", end.problem)
        assertEquals("Sent 1 of 2 to Documents — b.pdf: offline",
            SendTargets.result(end.dest, end.done, end.total, end.problem))
    }
}
