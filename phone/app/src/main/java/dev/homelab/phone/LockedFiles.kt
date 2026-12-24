package dev.homelab.phone

import android.graphics.BitmapFactory
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

/**
 * 2026-12-06 (owner): "a locked video and file place for Tor downloads and other stuff that needs a password and can only
 * be accessed through the manager account and device, with the ability to see videos".
 * Server side: agent/locked_store.py + routes_locked.py (encrypted on disk, the key only in the server's memory while
 * this phone has it unlocked, locks itself after 15 idle minutes). Videos and music play in the normal player
 * (library kind "locked", read piece by piece, nothing plain is kept on the phone); photos open here in memory.
 * The screen is marked secure (no screenshots, hidden in Recents) while it is open.
 */
@Composable
fun LockedFilesScreen(id: String, nav: NavHostController) {
    val confirm = rememberConfirm()   // 2026-12-22 (QoL 9)
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val r = rememberRunner()
    var status by keptState<JSONObject?>("LockedFiles.LockedFilesScreen.status:$id", null)
    var files by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var importable by remember { mutableStateOf<List<JSONObject>>(emptyList()) }
    var pw by remember { mutableStateOf("") }
    var pw2 by remember { mutableStateOf("") }
    var msg by remember { mutableStateOf<String?>(null) }
    var tick by remember { mutableIntStateOf(0) }
    var viewing by remember { mutableStateOf<JSONObject?>(null) }
    var upload by remember { mutableStateOf<String?>(null) }
    var offerBio by remember { mutableStateOf<String?>(null) }   // password just typed, offered for the fingerprint
    var autoBio by remember { mutableStateOf(true) }

    // No screenshots / Recents preview of the locked place.
    DisposableEffect(Unit) {
        val w = (ctx as? android.app.Activity)?.window
        w?.addFlags(android.view.WindowManager.LayoutParams.FLAG_SECURE)
        onDispose { w?.clearFlags(android.view.WindowManager.LayoutParams.FLAG_SECURE) }
    }
    LaunchedEffect(id, tick) {
        status = runCatching { Repo.lockedStatus(id) }.onFailure { msg = it.message }.getOrNull()
        if (status?.optBoolean("unlocked") == true) {
            files = runCatching { Repo.lockedFiles(id)?.optJSONArray("items").objects() }.getOrDefault(emptyList())
            importable = runCatching { Repo.lockedImportable(id)?.optJSONArray("items").objects() }.getOrDefault(emptyList())
        } else { files = emptyList(); importable = emptyList() }
    }
    val pick = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri: Uri? ->
        if (uri == null) return@rememberLauncherForActivityResult
        scope.launch {
            val name = runCatching {
                ctx.contentResolver.query(uri, arrayOf(android.provider.OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
                    if (c.moveToFirst()) c.getString(0) else null
                }
            }.getOrNull() ?: "file"
            upload = "Encrypting $name…"
            val res = runCatching {
                withContext(Dispatchers.IO) {
                    ctx.contentResolver.openInputStream(uri)!!.use { input ->
                        val up = java.util.UUID.randomUUID().toString().take(12)
                        val buf = ByteArray(3 * 1024 * 1024)
                        var part = 0
                        var sent = 0L
                        var n = readFull(input, buf)
                        while (true) {
                            val chunk = if (n > 0) buf.copyOf(n) else ByteArray(0)
                            val next = if (n > 0) readFull(input, buf) else 0
                            Repo.lockedUploadPart(id, name, up, part, last = next <= 0, bytes = chunk)
                            sent += chunk.size; part++
                            upload = "Sending $name… ${sent / 1_048_576} MB"
                            if (next <= 0) break
                            n = next
                        }
                    }
                }
            }
            upload = null
            msg = res.fold({ "Added $name to Locked files. The copy on this phone is still there — delete it yourself if you want." },
                { "Could not add it: ${it.message}" })
            tick++
        }
    }

    viewing?.let { f ->
        LockedImageViewer(id, f) { viewing = null }
        return
    }

    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Locked files", { nav.popBackStack() }, kicker = "Private // Locked")
        Column(Modifier.padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            val st = status
            when {
                st == null -> Lbl(msg ?: "Asking the server…")
                !st.optBoolean("setup") -> {
                    EmptyArt(EmptyKind.LOCK, "Make your locked place", "Files here are encrypted on the server. Only this phone (a manager) with your password can open them.")
                    OutlinedTextField(pw, { pw = it }, label = { Text("New password (8+ characters)") }, singleLine = true,
                        visualTransformation = PasswordVisualTransformation(), keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                        modifier = Modifier.fillMaxWidth())
                    OutlinedTextField(pw2, { pw2 = it }, label = { Text("Same password again") }, singleLine = true,
                        visualTransformation = PasswordVisualTransformation(), keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                        modifier = Modifier.fillMaxWidth())
                    Hint("There is no way to get the files back without this password. Write it down somewhere safe.")
                    HlButton("Create", fill = true, enabled = pw.length >= 8 && pw == pw2 && !r.busy) {
                        r.run { Repo.lockedSetup(id, pw); pw = ""; pw2 = ""; tick++ }
                    }
                }
                !st.optBoolean("unlocked") -> {
                    LaunchedEffect(Unit) {
                        if (autoBio && BioLock.enabled(ctx, id)) {
                            autoBio = false
                            BioLock.unlock(ctx, id) { saved, err ->
                                if (saved != null) r.run { Repo.lockedUnlock(id, saved); tick++ } else if (err != null) msg = err
                            }
                        }
                    }
                    EmptyArt(EmptyKind.LOCK, "Locked", if (BioLock.enabled(ctx, id)) "Touch the fingerprint sensor, or type your password." else "Type your password to open it on this phone.")
                    OutlinedTextField(pw, { pw = it }, label = { Text("Password") }, singleLine = true,
                        visualTransformation = PasswordVisualTransformation(), keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                        modifier = Modifier.fillMaxWidth())
                    HlButton(if (r.busy) "Opening…" else "Unlock", fill = true, enabled = pw.isNotBlank() && !r.busy) {
                        val typed = pw
                        r.run {
                            Repo.lockedUnlock(id, typed); pw = ""
                            if (BioLock.supported(ctx) && !BioLock.enabled(ctx, id)) offerBio = typed
                            tick++
                        }
                    }
                    // 2026-12-07 (owner): fingerprint instead of the password (BioLock.kt)
                    if (BioLock.enabled(ctx, id)) {
                        HlButton("Unlock with fingerprint", fill = true, enabled = !r.busy) {
                            BioLock.unlock(ctx, id) { saved, err ->
                                if (saved != null) r.run { Repo.lockedUnlock(id, saved); tick++ }
                                else if (err != null) msg = err
                            }
                        }
                    }
                }
                else -> {
                    offerBio?.let { typed ->
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text("Open with your fingerprint next time?", fontSize = 13.sp, modifier = Modifier.weight(1f))
                            HlButton("Yes", small = true) {
                                BioLock.enroll(ctx, id, typed) { err -> msg = err ?: "Fingerprint on. Next time just touch the sensor."; offerBio = null }
                            }
                            HlButton("No", small = true) { offerBio = null }
                        }
                    }
                    ChipRow {
                        if (BioLock.enabled(ctx, id)) HlChip("Fingerprint off", false) { BioLock.forget(ctx, id); msg = "Fingerprint off; the password is needed again." }
                        HlChip("🔒 Lock now", false) { scope.launch { runCatching { Repo.lockedLock(id) }; tick++ } }
                        HlChip("＋ Add from phone", false) { pick.launch(arrayOf("*/*")) }
                        HlChip("⟳", false) { tick++ }
                    }
                    Lbl("Locks itself after ${st.optInt("idle_minutes", 15)} minutes without use · ${files.size} files", mono = true)
                    if (importable.isNotEmpty()) {
                        GroupLbl("Tor downloads waiting (not encrypted yet)")
                        importable.take(10).forEach { f ->
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(f.optString("name"), fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                                HlButton("Move in", small = true) {
                                    r.run { Repo.lockedImport(id, f.optString("path")); msg = "Moved ${f.optString("name")} into Locked files."; tick++ }
                                }
                            }
                        }
                    }
                }
            }
            upload?.let { Lbl(it) }
            msg?.let { Text(it, fontSize = 12.sp, color = ThemeState.palette.mute) }
            r.error?.let { ErrorFix(it) }
        }
        if (status?.optBoolean("unlocked") == true) {
            if (files.isEmpty()) EmptyArt(EmptyKind.FOLDER, "Nothing locked yet", "Download from the Tor browser with “Locked files”, or add from this phone.")
            LazyColumn(Modifier.fillMaxSize().padding(horizontal = 12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                items(files, key = { it.optString("id") }) { f ->
                    val kind = f.optString("kind")
                    Row(Modifier.fillMaxWidth().clickable {
                        when (kind) {
                            "video", "audio" -> nav.navigate("play/${Uri.encode(id)}/locked/${Uri.encode(f.optString("id"))}")
                            "image" -> viewing = f
                            else -> msg = "This kind of file can't be opened here yet."
                        }
                    }.padding(vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                        Text(when (kind) { "video" -> "🎬"; "image" -> "🖼"; "audio" -> "🎵"; else -> "📄" }, fontSize = 22.sp, lineHeight = 27.sp)
                        Column(Modifier.weight(1f).padding(start = 10.dp)) {
                            Text(f.optString("name"), fontSize = 14.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                            Lbl("${f.optLong("size") / 1_048_576} MB · ${f.optString("source").ifBlank { "added" }}")
                        }
                        HlButton("Delete", small = true, color = Bad) {
                            confirm.ask("Delete “${f.optString("name")}”? This cannot be undone.") { r.run { Repo.lockedDelete(id, f.optString("id")); tick++ } }
                        }
                    }
                }
            }
        }
    }
}

/** A locked photo, decrypted by the server into this phone's memory only (never saved). */
@Composable
private fun LockedImageViewer(id: String, f: JSONObject, onClose: () -> Unit) {
    var bmp by remember { mutableStateOf<android.graphics.Bitmap?>(null) }
    var err by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(f.optString("id")) {
        runCatching {
            withContext(Dispatchers.IO) {
                val out = java.io.ByteArrayOutputStream()
                var off = 0L
                val total = f.optLong("size")
                while (off < total || off == 0L) {
                    val b = Repo.lockedBytes(id, f.optString("id"), off, 4 * 1024 * 1024)
                    if (b.isEmpty()) break
                    out.write(b); off += b.size
                    if (out.size() > 60 * 1024 * 1024) error("too big to show")
                }
                val bytes = out.toByteArray()
                val o = BitmapFactory.Options().apply { inJustDecodeBounds = true }
                BitmapFactory.decodeByteArray(bytes, 0, bytes.size, o)
                var sample = 1
                while (o.outWidth / (sample * 2) >= 2400) sample *= 2
                BitmapFactory.decodeByteArray(bytes, 0, bytes.size, BitmapFactory.Options().apply { inSampleSize = sample })
            }
        }.onSuccess { bmp = it }.onFailure { err = it.message ?: "Could not open it" }
    }
    androidx.activity.compose.BackHandler(onBack = onClose)
    Box(Modifier.fillMaxSize().background(Color.Black).clickable(onClick = onClose), contentAlignment = Alignment.Center) {
        bmp?.let { Image(it.asImageBitmap(), f.optString("name"), Modifier.fillMaxSize(), contentScale = ContentScale.Fit) }
            ?: Text(err ?: "Opening…", color = Color.White)
    }
}
