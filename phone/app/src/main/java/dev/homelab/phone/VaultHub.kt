package dev.homelab.phone

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.navigation.NavHostController

/**
 * 2026-12-07 (owner: "join vault, authenticator and locked files into one"): one Vault with three tabs. The old routes
 * (vault/, authenticator/, locked/) all open here on their own tab, so search, the camera's otpauth link and shortcuts keep working.
 */
@Composable
fun VaultHubScreen(id: String, nav: NavHostController, start: String = "passwords") {
    var tab by rememberSaveable { mutableStateOf(start) }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader("Vault", { nav.popBackStack() }, kicker = "Manager // Private")
        ChipRow {
            listOf("passwords" to "Passwords", "codes" to "2FA codes", "locked" to "Locked files").forEach { (k, l) -> HlChip(l, tab == k) { tab = k } }
        }
        CompositionLocalProvider(LocalInHub provides true) {
            Box(Modifier.fillMaxSize()) {
                when (tab) {
                    "codes" -> AuthenticatorScreen(id, nav)
                    "locked" -> LockedFilesScreen(id, nav)
                    else -> VaultScreen(id, nav)
                }
            }
        }
    }
}
