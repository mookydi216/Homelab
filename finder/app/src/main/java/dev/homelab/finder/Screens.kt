@file:OptIn(ExperimentalMaterial3Api::class)

package dev.homelab.finder

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FloatingActionButton
import androidx.compose.material3.Icon
import androidx.compose.material3.ListItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.navigation.NavHostController
import kotlinx.coroutines.launch

private fun NavHostController.go(vararg parts: String) = navigate(parts.joinToString("/") { android.net.Uri.encode(it) })

@Composable
fun HomeScreen(nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val avail by Updater.available.collectAsState()
    Scaffold(
        topBar = {
            val ctx = LocalContext.current
            val scope = rememberCoroutineScope()
            val upd by Updater.status.collectAsState()
            TopAppBar(title = { Text("Watch Finder") }, actions = {
                if (servers.isNotEmpty()) TextButton(onClick = {
                    if (!Updater.mayInstall(ctx)) ctx.startActivity(Updater.allowIntent(ctx))
                    else scope.launch {
                        Updater.status.value = runCatching { Updater.check(ctx, servers.first(), install = true) }.getOrElse { it.message ?: "Failed" }
                    }
                }) { Text(upd ?: "Update") }
            })
        },
        floatingActionButton = { FloatingActionButton(onClick = { nav.navigate("add") }) { Icon(Icons.Default.Add, "Add") } },
    ) { pad ->
        LazyColumn(contentPadding = PaddingValues(16.dp, pad.calculateTopPadding() + 8.dp, 16.dp, 96.dp)) {
            avail?.let { (_, name, _) ->
                item(key = "update") {
                    val ctx = LocalContext.current
                    val scope = rememberCoroutineScope()
                    val upd by Updater.status.collectAsState()
                    Card(Modifier.fillMaxWidth().padding(bottom = 12.dp)) {
                        Column(Modifier.padding(16.dp)) {
                            Text("⬆ Update available: $name", style = MaterialTheme.typography.titleMedium)
                            Text(upd ?: "A newer Watch Finder is ready on your server.")
                            TextButton(onClick = {
                                if (!Updater.mayInstall(ctx)) ctx.startActivity(Updater.allowIntent(ctx))
                                else scope.launch {
                                    Updater.status.value = runCatching { Updater.check(ctx, servers.first(), install = true) }.getOrElse { it.message ?: "Failed" }
                                }
                            }) { Text("Update now") }
                        }
                    }
                }
            }
            if (servers.isEmpty()) {
                item {
                    Card(Modifier.fillMaxWidth()) {
                        Column(Modifier.padding(16.dp)) {
                            Text("No watch yet", style = MaterialTheme.typography.titleMedium)
                            Text("Tap + and pair with your homelab (the same five words the agent prints), " +
                                "then your watch shows up here to locate.")
                        }
                    }
                }
            }
            items(servers, key = { it.id }) { s ->
                ListItem(
                    headlineContent = { Text(s.name) },
                    supportingContent = { Text("Tap to see it on the map") },
                    leadingContent = { Dot(Good) },
                    modifier = Modifier.fillMaxWidth().clickable { nav.go("locator", s.id) },
                )
            }
        }
    }
}

@Composable
fun AddServerScreen(nav: NavHostController) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    val status by Lan.status.collectAsState()
    var found by remember { mutableStateOf<List<Lan.Found>?>(null) }
    var picked by remember { mutableStateOf<Lan.Found?>(null) }
    var words by remember { mutableStateOf("") }
    var url by remember { mutableStateOf("") }
    var addrWords by remember { mutableStateOf("") }
    var error by remember { mutableStateOf<String?>(null) }
    fun scan() {
        error = null; found = null
        scope.launch { runCatching { found = Lan.scan(ctx) }.onFailure { error = it.message; found = emptyList() } }
    }
    LaunchedEffect(Unit) { scan() }
    Scaffold(topBar = { BackBar("Pair", nav) }) { pad ->
        Column(Modifier.padding(pad).padding(16.dp).verticalScroll(rememberScrollState()).imePadding()) {
            SectionTitle("On this Wi-Fi")
            status?.let { Text(it) }
            found?.let { list ->
                if (list.isEmpty() && error == null) Text("No homelab found. Is the agent running on your PC?")
                list.forEach { f ->
                    ListItem(
                        headlineContent = { Text(f.name) },
                        supportingContent = { Text(if (f.pairable) "${f.base} · pairing open" else "${f.base} · run pair on it first") },
                        leadingContent = { Dot(if (f.pairable) Good else Warn) },
                        modifier = Modifier.clickable { picked = f },
                    )
                }
            }
            OutlinedButton(onClick = ::scan) { Text("Scan again") }
            picked?.let { f ->
                SectionTitle("Pair with ${f.name}")
                Text("Type the five words the agent printed.")
                OutlinedTextField(words, { words = it }, label = { Text("pairing words") }, singleLine = true, modifier = Modifier.fillMaxWidth())
                Button(onClick = {
                    error = null
                    scope.launch {
                        runCatching { Lan.pair(f, words) }
                            .onSuccess { Repo.saveServer(it); nav.popBackStack() }
                            .onFailure { error = it.message }
                    }
                }) { Text("Pair") }
            }
            SectionTitle("Or add by address")
            Text("The server's address (its tunnel, or http://ip:8791) and the five pairing words. Works away from home too.", style = MaterialTheme.typography.bodySmall)
            OutlinedTextField(url, { url = it }, label = { Text("https://… or http://192.168.…") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(addrWords, { addrWords = it }, label = { Text("pairing words") }, singleLine = true, modifier = Modifier.fillMaxWidth())
            OutlinedButton(enabled = url.isNotBlank() && addrWords.isNotBlank(), onClick = {
                error = null
                scope.launch {
                    runCatching { Lan.pair(Lan.lookup(url), addrWords) }
                        .onSuccess { Repo.saveServer(it); nav.popBackStack() }
                        .onFailure { error = it.message ?: "Could not pair" }
                }
            }) { Text("Pair") }
            error?.let { Text(it, color = Bad) }
        }
    }
}
