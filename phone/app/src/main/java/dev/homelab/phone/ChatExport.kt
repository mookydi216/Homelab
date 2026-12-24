package dev.homelab.phone

import android.content.Context
import android.content.Intent
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import android.graphics.pdf.PdfDocument
import android.net.Uri
import android.util.Base64
import androidx.core.content.FileProvider
import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * AI chat exports (2.97). Plain Markdown is the readable, lossless route; the PDF route is a simple on-phone
 * renderer with basic word wrapping so a conversation can be shared or printed without sending it to the server.
 * Both write through the app's cache/open folder (the FileProvider <cache-path> already registered in the manifest)
 * and also drop a copy into Downloads/Homelab via the same helper the converter uses.
 */
object ChatExport {
    private const val PAGE_W = 595   // A4-ish, in PDF points
    private const val PAGE_H = 842

    /** A readable plain Markdown transcript: title, date, model, then each message and its attachments/sources. */
    fun markdown(chat: JSONObject, msgs: List<JSONObject>): String {
        val sb = StringBuilder()
        sb.append("# ").append(chat.optString("title").ifBlank { "Chat export" }).append("\n\n")
        val at = chat.optLong("at")
        if (at > 0) sb.append("_Exported ").append(dateLabel(at)).append("_\n\n")
        val model = chat.optString("model")
        if (model.isNotBlank()) sb.append("**Model:** ").append(stripLatest(model)).append("\n\n")
        if (chat.optBoolean("duel")) {
            val a = stripLatest(chat.optString("duelA")).ifBlank { "Automatic" }
            val b = stripLatest(chat.optString("duelB")).ifBlank { "Automatic" }
            sb.append("**Duel:** A = ").append(a).append(" · B = ").append(b).append("\n\n")
        }
        msgs.forEach { m ->
            val role = when {
                m.optBoolean("duel") -> "Duel"
                m.optString("role") == "user" -> "User"
                m.optString("role") == "tool" -> "Tool"
                else -> "Assistant"
            }
            sb.append("**").append(role).append("**\n\n")
            if (m.optBoolean("duel")) {
                sb.append(duelText(m)).append("\n\n")
                m.optString("vote").takeIf { it.isNotBlank() }?.let {
                    sb.append("**Vote:** ").append(it.uppercase(Locale.getDefault())).append("\n\n")
                }
            } else {
                val body = textOf(m)
                if (body.isNotBlank()) sb.append(body).append("\n\n")
            }
            m.optJSONArray("images").strings().forEachIndexed { i, _ -> sb.append("![image ").append(i + 1).append("]\n") }
            m.optJSONArray("files").objects().forEach { f -> sb.append('`').append(f.optString("name")).append("`\n") }
            m.optJSONArray("sources").objects().forEach { s ->
                sb.append('[').append(s.optInt("n")).append("] ").append(s.optString("title"))
                val snippet = s.optString("snippet")
                if (snippet.isNotBlank()) sb.append(" — ").append(snippet)
                sb.append('\n')
            }
            sb.append('\n')
        }
        return sb.toString().trimEnd() + "\n"
    }

    /** Markdown or PDF bytes: a cache/open file (for sharing) plus a Downloads/Homelab copy. */
    private fun writeOut(ctx: Context, name: String, bytes: ByteArray): File {
        val safe = safeName(name)
        val dir = File(ctx.cacheDir, "open").apply { mkdirs() }
        val file = File(dir, safe)
        file.writeBytes(bytes)
        saveToDownloads(ctx, safe) { out -> out.write(bytes) }
        return file
    }

    fun saveText(ctx: Context, name: String, text: String): File =
        writeOut(ctx, name, text.toByteArray(Charsets.UTF_8))

    /** A paginated PDF with basic line wrapping, role labels, page numbers and up to two image thumbs per message. */
    fun pdf(ctx: Context, chat: JSONObject, msgs: List<JSONObject>): File {
        val doc = PdfDocument()
        val bodyPaint = Paint().apply { color = Color.DKGRAY; textSize = 11f; isAntiAlias = true }
        val headPaint = Paint().apply { color = Color.rgb(28, 28, 32); textSize = 18f; isFakeBoldText = true; isAntiAlias = true }
        val rolePaint = Paint().apply { color = Color.rgb(58, 84, 140); textSize = 12f; isFakeBoldText = true; isAntiAlias = true }
        val smallPaint = Paint().apply { color = Color.GRAY; textSize = 9f; isAntiAlias = true }
        val margin = 48f
        val width = PAGE_W.toFloat() - margin * 2
        var page: PdfDocument.Page? = null
        var canvas: Canvas? = null
        var y = margin
        var pageNo = 0

        fun startPage() {
            pageNo++
            page = doc.startPage(PdfDocument.PageInfo.Builder(PAGE_W, PAGE_H, pageNo).create())
            canvas = page!!.canvas
            canvas!!.drawColor(Color.WHITE)
            y = margin
        }

        fun endPage() {
            val p = page ?: return
            p.canvas.drawText(pageNo.toString(), PAGE_W - margin - 18f, PAGE_H - 18f, smallPaint)
            doc.finishPage(p)
            page = null
            canvas = null
        }

        fun ensure(height: Float) {
            if (page == null || y + height > PAGE_H - margin) { endPage(); startPage() }
        }

        fun lines(text: String, paint: Paint, leading: Float) {
            wrap(paint, text, width).forEach { line ->
                ensure(leading)
                canvas!!.drawText(line, margin, y, paint)
                y += leading
            }
        }

        fun gap(height: Float) { ensure(height); y += height }

        startPage()
        lines(chat.optString("title").ifBlank { "Chat export" }, headPaint, 24f)
        val at = chat.optLong("at")
        if (at > 0) lines("Exported ${dateLabel(at)}", smallPaint, 14f)
        val model = chat.optString("model")
        if (model.isNotBlank()) lines("Model: ${stripLatest(model)}", smallPaint, 14f)
        if (chat.optBoolean("duel")) {
            val duelA = stripLatest(chat.optString("duelA")).ifBlank { "Automatic" }
            val duelB = stripLatest(chat.optString("duelB")).ifBlank { "Automatic" }
            lines("Duel: A = $duelA · B = $duelB", smallPaint, 14f)
        }
        gap(12f)

        msgs.forEach { m ->
            val role = when {
                m.optBoolean("duel") -> "Duel"
                m.optString("role") == "user" -> "User"
                m.optString("role") == "tool" -> "Tool"
                else -> "Assistant"
            }
            lines(role, rolePaint, 17f)
            val body = if (m.optBoolean("duel")) duelText(m) else textOf(m)
            if (body.isNotBlank()) lines(body, bodyPaint, 16f)
            if (m.optBoolean("duel") && m.optString("vote").isNotBlank()) {
                lines("Vote: ${m.optString("vote").uppercase(Locale.getDefault())}", smallPaint, 14f)
            }
            m.optJSONArray("images").strings().take(2).forEach { data ->
                val bytes = runCatching { Base64.decode(data, Base64.DEFAULT) }.getOrNull() ?: return@forEach
                val bmp = BitmapFactory.decodeByteArray(bytes, 0, bytes.size) ?: return@forEach
                val scale = minOf(1f, width / bmp.width.toFloat(), 150f / bmp.height.toFloat())
                val w = bmp.width * scale
                val h = bmp.height * scale
                ensure(h + 8f)
                canvas!!.drawBitmap(bmp, null, RectF(margin, y, margin + w, y + h), null)
                bmp.recycle()
                y += h + 8f
            }
            m.optJSONArray("files").objects().forEach { f -> lines("[file] ${f.optString("name")}", smallPaint, 13f) }
            m.optJSONArray("sources").objects().forEach { s ->
                lines("[${s.optInt("n")}] ${s.optString("title")} — ${s.optString("snippet")}", smallPaint, 13f)
            }
            gap(10f)
        }
        endPage()
        val bytes = ByteArrayOutputStream().use { out -> doc.writeTo(out); out.toByteArray() }
        doc.close()
        return writeOut(ctx, safeName(chat.optString("title").ifBlank { "chat" }) + ".pdf", bytes)
    }

    /** Hand the cache file to another app; FileProvider's authority is ${applicationId}.files (see the manifest). */
    fun share(ctx: Context, file: File, mime: String) {
        val uri: Uri = FileProvider.getUriForFile(ctx, ctx.packageName + ".files", file)
        val intent = Intent(Intent.ACTION_SEND).putExtra(Intent.EXTRA_STREAM, uri)
            .setType(mime).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        ctx.startActivity(Intent.createChooser(intent, "Share chat export"))
    }

    // --------------------------------------------------------------------------- small helpers

    private fun safeName(name: String): String = name.replace(Regex("[^A-Za-z0-9 ._-]"), "_")
        .trim().take(120).ifBlank { "chat" }

    private fun stripLatest(model: String): String = model.trim().removeSuffix(":latest")

    private fun dateLabel(ms: Long): String = runCatching {
        SimpleDateFormat("yyyy-MM-dd HH:mm", Locale.getDefault()).format(Date(ms))
    }.getOrDefault("")

    /** Same shape as the bubble's display text: the plain `text` copy or a multimodal content array. */
    private fun textOf(m: JSONObject): String {
        val stored = m.optString("text")
        if (stored.isNotBlank()) return stored
        return when (val c = m.opt("content")) {
            is String -> c
            is JSONArray -> (0 until c.length()).mapNotNull { i ->
                runCatching { (c.opt(i) as? JSONObject)?.takeIf { it.optString("type") == "text" }?.optString("text") }.getOrNull()
            }.filter { it.isNotBlank() }.joinToString("\n")
            else -> ""
        }
    }

    private fun duelText(m: JSONObject): String {
        val base = listOf("a", "b").joinToString("\n\n") { k ->
            val s = m.optJSONObject(k) ?: return@joinToString ""
            val name = stripLatest(s.optString("model")).ifBlank { "Automatic" }
            "${k.uppercase(Locale.getDefault())} · $name\n${s.optString("text").ifBlank { "(no answer)" }}"
        }
        val vote = m.optString("vote")
        return if (vote.isBlank()) base else "$base\n\nVote: ${vote.uppercase(Locale.getDefault())}"
    }

    /** Paint.breakText word wrapping: good enough for prose, with hard-breaks for unbreakable long tokens. */
    private fun wrap(paint: Paint, text: String, maxWidth: Float): List<String> {
        val normalized = text.replace("\r\n", "\n").replace('\r', '\n')
        if (normalized.isEmpty()) return listOf("")
        val out = mutableListOf<String>()
        normalized.split('\n').forEach { raw ->
            var rest = raw
            if (rest.isEmpty()) { out += ""; return@forEach }
            while (rest.isNotEmpty()) {
                val n = paint.breakText(rest, true, maxWidth, null)
                if (n <= 0) {
                    out += rest.take(1)
                    rest = rest.drop(1)
                } else {
                    out += rest.substring(0, n)
                    rest = rest.substring(n)
                }
            }
        }
        return out
    }
}
