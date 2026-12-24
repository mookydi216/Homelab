package dev.homelab.finder

import android.app.Application
import android.net.Uri
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.navigation.NavBackStackEntry
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController

class App : Application() {
    override fun onCreate() {
        super.onCreate()
        Repo.init(this)
    }
}

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        setContent {
            FinderTheme {
                val nav = rememberNavController()
                NavHost(nav, startDestination = "home") {
                    composable("home") { HomeScreen(nav) }
                    composable("add") { AddServerScreen(nav) }
                    composable("locator/{id}") { LocatorScreen(it.arg("id"), nav) }
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        Repo.foreground = true
        Repo.servers.value.firstOrNull()?.let { Updater.maybeCheck(this, it); Updater.peek(this, it) }
    }

    override fun onPause() {
        Repo.foreground = false
        super.onPause()
    }
}

private fun NavBackStackEntry.arg(name: String) = Uri.decode(arguments?.getString(name) ?: "")
