package dev.homelab.phone

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/** Paperless card mapping and the search used by the Documents page (no Android classes). */
class DocumentsUiTest {
    private fun row(vararg pairs: Pair<String, Any?>) = JSONObject().apply {
        pairs.forEach { (k, v) -> if (v != null) put(k, v) }
    }

    private fun response(vararg rows: JSONObject) =
        JSONObject().put("results", JSONArray().apply { rows.forEach { put(it) } })

    private val bill = row(
        "id" to 12, "title" to "Electricity bill November",
        "created" to "2026-11-20T09:15:00Z", "added" to "2026-11-21T10:00:00Z",
        "snippet" to "Total due: 84.20", "tags" to JSONArray().put(7).put(9),
        "tag_names" to JSONArray().put("Home").put("Bills"),
        "download" to "/v1/paperless/doc/12/download")

    @Test fun mapsTitleDateTagsSnippetAndPaths() {
        val card = DocumentsUi.cards(response(bill)).single()

        assertEquals("12", card.id)
        assertEquals("Electricity bill November", card.title)
        assertEquals("2026-11-20", card.date)
        assertEquals(listOf("Home", "Bills"), card.tags)
        assertEquals("Total due: 84.20", card.snippet)
        assertEquals("/v1/paperless/doc/12/download", card.download)
        assertEquals("/v1/paperless/doc/12/thumb", card.thumb)
    }

    @Test fun fallsBackToAddedFileNameAndNumericTags() {
        val card = DocumentsUi.cards(response(row(
            "id" to "44", "file_name" to "receipt.pdf", "added" to "2026-10-02",
            "tags" to JSONArray().put(3)))).single()

        assertEquals("receipt.pdf", card.title)
        assertEquals("2026-10-02", card.date)
        assertEquals(listOf("Tag 3"), card.tags)
        assertEquals("/v1/paperless/doc/44/download", card.download)
    }

    @Test fun skipsRowsWithoutIdsAndHandlesEmptyResults() {
        val cards = DocumentsUi.cards(response(row("title" to "No id"), bill))
        assertEquals(listOf("12"), cards.map { it.id })
        assertTrue(DocumentsUi.cards(null).isEmpty())
        assertTrue(DocumentsUi.cards(JSONObject()).isEmpty())
    }

    @Test fun blankSearchReturnsEveryCard() {
        val cards = DocumentsUi.cards(response(bill))
        assertEquals(cards, DocumentsUi.filter(cards, ""))
        assertEquals(cards, DocumentsUi.filter(cards, "   "))
    }

    @Test fun searchMatchesTitleTagDateAndSnippet() {
        val cards = DocumentsUi.cards(response(bill))
        assertTrue(DocumentsUi.filter(cards, "ELECTRICITY").isNotEmpty())
        assertTrue(DocumentsUi.filter(cards, "  bills, november! ").isNotEmpty())
        assertTrue(DocumentsUi.filter(cards, "2026-11-20").isNotEmpty())
        assertTrue(DocumentsUi.filter(cards, "84.20").isNotEmpty())
        assertTrue(DocumentsUi.filter(cards, "home").isNotEmpty())
    }

    @Test fun everyTypedWordMustMatchAndNoMatchIsEmpty() {
        val cards = DocumentsUi.cards(response(bill))
        assertTrue(DocumentsUi.filter(cards, "home electricity").isNotEmpty())
        assertTrue(DocumentsUi.filter(cards, "home electricity 1999").isEmpty())
        assertTrue(DocumentsUi.filter(cards, "water").isEmpty())
    }
}
