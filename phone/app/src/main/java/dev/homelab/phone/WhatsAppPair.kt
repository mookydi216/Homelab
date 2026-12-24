package dev.homelab.phone

import android.graphics.BitmapFactory
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.delay
import org.json.JSONObject

/**
 * 2026-12-06 (owner: "add a way to pair WhatsApp through the app", "the pair screen must also let me put the number"):
 * the assistant's WhatsApp link (agent/routes_whatsapp.py POST /v1/whatsapp/pair, WAHA gateway on the server).
 * Type the number (it becomes the number the assistant answers), then either an 8-letter code to type in
 * WhatsApp > Linked devices > Link with phone number instead, or a QR to scan from another phone. Polls until linked.
 */
@Composable
fun WhatsAppPairScreen(id: String, nav: NavHostController) {
    val ctx = LocalContext.current
    val r = rememberRunner()
    var status by keptState<JSONObject?>("WhatsAppPair.WhatsAppPairScreen.status:$id", null)
    var number by remember { mutableStateOf("") }
    var filled by remember { mutableStateOf(false) }   // the saved number is put in once; clearing the box to type another must stick
    var code by remember { mutableStateOf<String?>(null) }
    var qr by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    LaunchedEffect(id, tick) {
        while (true) {
            status = runCatching { Repo.whatsappStatus(id) }.getOrNull()
            if (!filled) status?.optJSONArray("numbers")?.optString(0)?.takeIf { it.isNotBlank() }?.let {
                filled = true
                if (number.isBlank()) number = "+$it"
            }
            if (status?.optJSONObject("gateway")?.optString("state") == "WORKING") { code = null; qr = null; break }
            delay(if (code != null || qr != null) 4_000 else 15_000)
        }
    }
    val state = status?.optJSONObject("gateway")?.optString("state").orEmpty()
    val linked = state == "WORKING"
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("WhatsApp", { nav.popBackStack() }, kicker = "Assistant // WhatsApp")
        Column(Modifier.verticalScroll(rememberScrollState()).padding(horizontal = 14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Panel {
                PanelHead("Assistant on WhatsApp", when {
                    status == null -> "…"; linked -> "Linked"; status?.optBoolean("configured") != true -> "Not set up"; else -> "Not linked"
                }, if (linked) Good else Warn, small = true)
                Text(if (linked) "Linked as +${status?.optJSONObject("gateway")?.optString("me").orEmpty().substringBefore('@')}. " +
                    "Message the assistant from your WhatsApp; it only answers the numbers below."
                    else "Link a WhatsApp account so you can ask the assistant things and get files from anywhere.", fontSize = 13.sp)
            }
            OutlinedTextField(number, { number = it }, singleLine = true, label = { Text("Your WhatsApp number, with country code") },
                placeholder = { Text("+351 9…") }, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone), modifier = Modifier.fillMaxWidth())
            Lbl("The assistant answers only this number. Saved on your server.")
            if (!linked) {
                ChipRow {
                    HlChip(if (r.busy) "…" else "Get a code", false) {
                        r.run { qr = null; code = Repo.whatsappPair(id, number, qr = false)?.optString("code"); tick++ }
                    }
                    HlChip("Show a QR instead", false) {
                        r.run {
                            code = null
                            val b64 = Repo.whatsappPair(id, number, qr = true)?.optString("qr").orEmpty()
                            qr = if (b64.isBlank()) null else android.util.Base64.decode(b64, 0).let { BitmapFactory.decodeByteArray(it, 0, it.size) }
                            tick++
                        }
                    }
                    HlChip("Start over", false) { r.run { code = null; qr = null; Repo.whatsappPair(id, number, qr = false, restart = true)?.optString("code")?.let { code = it }; tick++ } }
                }
                code?.takeIf { it.isNotBlank() }?.let { c ->
                    Panel {
                        PanelHead("Your code", "a few minutes", Warn, small = true)
                        Text(c, fontSize = 34.sp, lineHeight = 41.sp, fontWeight = FontWeight.Bold, fontFamily = FontFamily.Monospace, modifier = Modifier.align(Alignment.CenterHorizontally))
                        HlButton("Copy code", small = true) {
                            ctx.getSystemService(android.content.ClipboardManager::class.java)?.setPrimaryClip(android.content.ClipData.newPlainText("code", c))
                        }
                        Text("In WhatsApp: Settings › Linked devices › Link a device › “Link with phone number instead”, then type this code. " +
                            "If it says error, tap Start over for a fresh code.", fontSize = 13.sp)
                    }
                }
                qr?.let { b ->
                    Panel {
                        PanelHead("Scan with WhatsApp", null)
                        Image(b.asImageBitmap(), "WhatsApp QR", Modifier.size(260.dp).align(Alignment.CenterHorizontally))
                        Text("Show this on another screen, or open this page on a second phone, and scan it from WhatsApp › Linked devices.", fontSize = 13.sp)
                    }
                }
            } else HlButton("Link another number / relink", small = true) { r.run { code = Repo.whatsappPair(id, number, qr = false, restart = true)?.optString("code"); tick++ } }
            r.error?.let { ErrorFix(it) }
        }
    }
}
