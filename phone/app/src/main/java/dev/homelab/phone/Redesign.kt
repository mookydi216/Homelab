package dev.homelab.phone

import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.animation.core.animateFloat
import kotlinx.coroutines.async
import androidx.compose.ui.graphics.Color
import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.Icon
import androidx.compose.ui.Alignment
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.OutlinedTextField
import androidx.compose.runtime.Composable
import kotlinx.coroutines.delay
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController
import kotlinx.coroutines.launch
import org.json.JSONObject

/*
 * 2.80 redesign (owner-approved preview "Version A, small boxes", 2026-11-16):
 *  - tabs Home / Media / Locate / Files / Server (Command folded into Server; its Manager screen kept as it was)
 *  - compact square boxes, three to a row, everywhere
 *  - every screen has ONE home and is in FEATURES, so the feature search finds all of them
 *  - Media and Files: the search bar is Find anything (inside your files); Home / Server: the feature search
 */

/** The preview's own line icons (owner: "use the same drawing as the preview"), 24-unit grid - draw with box = 24f. */
object PIco {
    // pr/pc live INSIDE the object: as top-level functions of this file they made PIco's start-up run this file's
    // start-up (FEATURES) while PIco was half built -> Feat(icon = null) -> crash at launch (2.84).
    private fun pr(x: Float, y: Float, w: Float, h: Float) = "M$x ${y}h${w}v${h}h${-w}z"
    private fun pc(cx: Float, cy: Float, r: Float) = "M${cx - r} ${cy}a$r $r 0 1 0 ${2 * r} 0a$r $r 0 1 0 ${-2 * r} 0"
    val BASE = pr(4f, 4f, 16f, 6f) + pr(4f, 14f, 16f, 6f)                                          // Home tab
    val BOOKS = "M3 5.5C5.5 4 9 4 12 6c3-2 6.5-2 9-.5V19c-2.5-1.5-6-1.5-9 .5-3-2-6.5-2-9-.5zM12 6v13.5"    // open book
    val LOCATE = pc(12f, 12f, 6f) + pc(12f, 12f, 1.5f) + "M12 2v4M12 18v4M2 12h4M18 12h4"
    val FOLDER = "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"
    val CHIP = pr(7f, 7f, 10f, 10f) + "M10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4"
    val PROTECT = "M12 3 4 6v6c0 5 3.5 8 8 9 4.5-1 8-4 8-9V6z"
    val MOVIES = pr(4f, 3f, 16f, 18f) + "M8 3v18M16 3v18M4 8h4M16 8h4M4 12h4M16 12h4M4 16h4M16 16h4"
    val MUSIC = "M9 18V5l11-2v13" + pc(6f, 18f, 3f) + pc(17f, 16f, 3f)
    val HEADPHONES = "M4 15v-3a8 8 0 0 1 16 0v3" + pr(3f, 14f, 4f, 6f) + pr(17f, 14f, 4f, 6f)
    val PHOTO = pr(3f, 5f, 18f, 14f) + pc(9f, 10f, 2f) + "M21 16l-5-5-9 8"
    val CAMERA = "M4 7h4l2-2h4l2 2h4v12H4z" + pc(12f, 13f, 3.5f)
    val DOWNLOAD = "M12 4v11m0 0-4-4m4 4 4-4M5 20h14"
    val NOTES = "M6 3h9l4 4v14H6zM14 3v5h5M9 12h7M9 16h7"
    val CLAUDE = "M4 5h16v11H9l-5 4zM10 9.5a2 2 0 1 1 2.8 1.8c-.5.2-.8.7-.8 1.2M12 14h.01"   // ask bubble
    val GAME = "M7 7h10a5 5 0 0 1 0 10H7A5 5 0 0 1 7 7zM7 10v4M5 12h4M16 11h.01M18 13h.01"
    val LIST = "M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"
    val CLOUD = "M7 18a5 5 0 0 1-.5-10A6 6 0 0 1 18 9a4.5 4.5 0 0 1 0 9z"
    val EDIT = "M14.7 6.3a4 4 0 0 0-5.4 5.4L3 18l3 3 6.3-6.3a4 4 0 0 0 5.4-5.4l-2.6 2.6-2.4-.6-.6-2.4z"  // wrench (file tools)
    val BOX = pr(8f, 8f, 12f, 12f) + "M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"    // copies (duplicates)
    val NET = "M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"  // link
    val SYNC = "M4 12a8 8 0 0 1 14-5.3L20 9M20 4v5h-5M20 12a8 8 0 0 1-14 5.3L4 15M4 20v-5h5"
    val COMMAND = pc(8f, 15f, 4f) + "M11 12l9-9M17 6l3 3"                                            // key (manager)
    val PLUS = pr(3f, 3f, 18f, 18f) + "M12 8v8M8 12h8"
    val TERMINAL = pr(3f, 4f, 18f, 16f) + "M7 9l3 3-3 3M13 15h4"
    val BOLT = "M13 2 4 14h7l-1 8 9-12h-7z"
    val SCREEN = pr(3f, 4f, 18f, 12f) + "M8 20h8M12 16v4"
    val MODULES = "M3 11 12 4l9 7v9a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"                                 // home (lights, add-ons)
    val APPS = pr(3f, 3f, 7f, 7f) + pr(14f, 3f, 7f, 7f) + pr(3f, 14f, 7f, 7f) + pr(14f, 14f, 7f, 7f)
    val POWER = "M12 3v8M6.3 7.3a8 8 0 1 0 11.4 0"
    val GEAR = pc(12f, 12f, 3f) + "M12 2v3M12 19v3M4.2 4.2l2.1 2.1M17.7 17.7l2.1 2.1M2 12h3M19 12h3M4.2 19.8l2.1-2.1M17.7 6.3l2.1-2.1"
    val CLOCK = pc(12f, 12f, 9f) + "M12 7v5l3 2"
    val PULSE = "M3 12h4l3-8 4 16 3-8h4"
    val VAULT = pr(3f, 4f, 18f, 16f) + pc(12f, 12f, 3.5f) + "M12 8.5V7M15.5 12H17"
    val USB = "M12 3v14M8 7l4-4 4 4M7 13v2l5 3 5-3v-2" + pc(12f, 20f, 1.5f)
    val DRIVE = pr(3f, 12f, 18f, 7f) + "M5 12 7 5h10l2 7M7 15.5h.01"
    val SEND = "M3 11l18-8-8 18-2-8z"
    val MIC = pr(9f, 3f, 6f, 11f) + "M5 11a7 7 0 0 0 14 0M12 18v3"
    val FIND = pc(11f, 11f, 7f) + "M20 20l-3.5-3.5M8 11h6M11 8v6"
    // 2026-11-22: the settings panels had six identical gears. Each of these keeps the same 24-unit stroke style.
    val CLIPBOARD = pr(6f, 4f, 12f, 17f) + "M9 4V2h6v2M9 9h6M9 13h6M9 17h4"
    val EVENT = pr(4f, 4f, 16f, 16f) + "M8 8h8M8 12h8M8 16h5M12 5.5h.01"
    val TUNNEL = "M3 20V10a9 9 0 0 1 18 0v10M8 20v-9M12 20v-9M16 20v-9M12 3v6M9 6l3 3 3-3"
    val DEVICES = pr(4f, 3f, 9f, 14f) + "M7 20h3M16 8a3 3 0 0 1 3 3v6a3 3 0 0 1-6 0v-6a3 3 0 0 1 3-3zM16 5h2"
    val CHECK = pr(5f, 4f, 14f, 16f) + "M9 4V2h6v2M8 12l2.5 2.5L16 9M8 17h8"
    val AI = "M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8zM18 16l.7 1.8L20.5 18.5l-1.8.7L18 21l-.7-1.8-1.8-.7 1.8-.7z"
    val YOUTUBE = "M3 8a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3v8a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3zM10 9l5 3-5 3z"
    val DONGLE = pr(6f, 9f, 12f, 10f) + "M9 9V5h6v4M9 14h.01M15 14h.01M9 17h6M3 12h3M18 12h3"
    val PROGRAM = "M8 7 4 12l4 5M16 7l4 5-4 5M13 5l-2 14"
    val MAP = "M3 6l6-3 6 3 6-3v15l-6 3-6-3-6 3zM9 3v15M15 6v15"
    val SCAN = "M4 8V4h4M16 4h4v4M20 16v4h-4M8 20H4v-4M7 12h10M7 16h7M7 8h7"
    val STORAGE = "M4 6h16v4H4zM4 14h16v4H4zM7 8h.01M7 16h.01M13 8h4M13 16h4"
    val ALERT = "M6 17h12l-1.5-2V10a4.5 4.5 0 0 0-9 0v5zM10 20h4M12 4v2"
    val STAR = "M12 2.5l2.3 6.2 6.7.3-5.3 4.1 1.8 6.5L12 16.3 6.5 19.6l1.8-6.5L3 9l6.7-.3z"
}

/** One feature: where it lives (shown on search results), words people use for it, and where it opens. */
class Feat(val name: String, val where: String, val words: String, val icon: String, val manager: Boolean = false,
           val go: (String) -> String) {   // encoded server id -> route ("hub:x", "url:port" or a nav route)
    internal val nameLow = name.lowercase()
    internal val moreLow = "$words $where".lowercase()
}

/** Every screen of the app. Keep in step with MainActivity's routes (the guide "Find a feature" says so). */
val FEATURES: List<Feat> = listOf(
    // review 2 #7: actions you can type in the search box (they run straight away)
    Feat("Wake the gaming PC", "Action", "wake gaming pc turn on computer start pc", PIco.POWER, true) { "act:wakepc" },
    Feat("Put the gaming PC to sleep", "Action", "sleep gaming pc turn off computer", PIco.POWER, true) { "act:sleeppc" },
    Feat("Download only at night: on", "Action", "night downloads pause downloads by day slow", PIco.DOWNLOAD, true) { "act:nighton" },
    Feat("Download all day: on", "Action", "downloads all day resume full speed", PIco.DOWNLOAD, true) { "act:nightoff" },
    // 2026-11-22 places (owner's review picks): one place per kind of thing
    Feat("Watch", "Bottom bar", "watch films movies series anime videos jellyfin netflix", PIco.MOVIES) { "hub:watchhub" },
    Feat("Read", "Bottom bar", "read books manga music audiobooks library", PIco.BOOKS) { "hub:readhub" },
    Feat("Downloads", "Media", "downloads get torrent radarr sonarr lidarr prowlarr books films series music one search", PIco.DOWNLOAD, true) { "downloadshub/$it" },
    Feat("WhatsApp", "Assistant", "whatsapp link pair code qr assistant chat messages phone number", PIco.SEND, true) { "whatsapp/$it" },
    Feat("3D splats", "Media", "3d splat gaussian scan model photogrammetry video to 3d scene object room", PIco.PHOTO, true) { "splats/$it" },
    Feat("Photos", "Media", "photos gallery albums people faces camera search gallery homelab gallery pictures on this day memories years ago", PIco.PHOTO) { "photoshub/$it" },
    Feat("Machines", "Server", "machines computers gaming pc server stats cpu gpu ram wake sleep screen terminal", PIco.SCREEN, true) { "machines/$it" },
    Feat("Health", "Server", "health status disks drives backups containers services network temperature problems", PIco.PULSE) { "health/$it" },
    Feat("Storage on every device", "Server", "storage space free full phone handheld r36h disks per series where new things go watched leave bring back", PIco.STORAGE, true) { "phonestorage/$it" },
    Feat("Server settings", "Server", "server settings ad blocking briefing book sources alert rules power", PIco.GEAR, true) { "serversettings/$it" },
    Feat("AI", "Server", "ai chat local ai opencode agent models documents claude ask ai agent", PIco.CLAUDE) { "aihub/$it" },
    Feat("Manager area", "Server", "manager accounts pair passwords ssh keys vault updates security logs only managers", PIco.COMMAND, true) { "managerhub/$it" },
    // 2026-11-22 feature picks (server panels; search finds them, Home can pin them)
    Feat("Storage per account", "Manager", "storage per account cloud space quota usage", PIco.STORAGE, true) { "panel/$it/accountstorage" },
    Feat("Clipboard history", "Settings", "clipboard history copy paste devices", PIco.CLIPBOARD) { "panel/$it/clipboard" },
    Feat("T-Dongle", "Server › Machines", "t-dongle dongle usb stick lilygo hotspot sd card wake", PIco.DONGLE, true) { "dongle/$it" },
    Feat("Trip maps", "Home", "trip maps offline travel area keep map", PIco.MAP, true) { "panel/$it/trips" },
    Feat("Scan a document", "Files", "scan document paperless camera pdf receipt letter", PIco.SCAN) { "scandoc/$it" },
    // Home
    Feat("Briefing", "Home", "briefing morning summary today", PIco.CLOCK, true) { "briefing/$it" },
    Feat("Tor browser", "Internet", "tor browser onion dark web private anonymous browse", PIco.PROTECT) { "torbrowser/$it" },
    Feat("Locked files", "Server › Manager · Files", "locked private vault hidden secret encrypted password videos tor downloads", PIco.VAULT, true) { "locked/$it" },
    Feat("Screen recall", "Home", "screen recall screenshots timeline what was i doing history screen search", PIco.SCREEN, true) { "recall/$it" },
    Feat("Assistant", "Server", "assistant habits suggestions for now what i did undo autonomy learned nightly note likes", PIco.CLOCK, true) { "assistant/$it" },
    Feat("Security center", "Server › Manager", "security unknown devices mac logins scans expiry mark known alerts", PIco.PROTECT, true) { "security/$it" },
    // Media
    Feat("Movies", "Media", "movies films jellyfin", PIco.MOVIES) { "movies/$it" },
    Feat("Series", "Media", "series tv shows episodes jellyfin", PIco.MOVIES) { "series/$it" },
    Feat("Anime", "Media", "anime episodes watcher download watch series", PIco.MOVIES) { "anime/$it" },
    Feat("YouTube", "Media", "youtube videos download yt video watcher clips", PIco.YOUTUBE) { "videowatcher/$it" },
    Feat("TV & console", "Media", "tv hdmi console streaming moonlight sunshine game desktop screen jellyfin music bluetooth cable remote", PIco.SCREEN, true) { "tv/$it" },
    Feat("Music", "Media", "music albums artists songs queue", PIco.MUSIC) { "library/$it/music" },
    Feat("Books", "Media", "books epub pdf read reader audiobooks listen audio", PIco.BOOKS) { "library/$it/books" },
    // 3.26: paste a plain name list; the AI sorts it and the computer searches, downloads and sets everything up
    Feat("Import list", "Manga · Anime · Films · Books", "import list books manga series anime films movies music ai prompt download setup", PIco.CLAUDE, true) { "mediaimport/$it" },
    // 2026-11-23 (owner): every audiobook in one list - play, keep on the phone, find the e-book, delete
    Feat("Audiobooks", "Media", "audiobooks audio books listen m4b mp3 narration", PIco.MUSIC) { "audiobooks/$it" },
    Feat("Manga", "Media", "manga comics chapters series follow download offline new read", PIco.BOOKS) { "mangahub" },
    Feat("People (faces)", "Media › Photos", "people faces names immich", PIco.PHOTO) { "people/$it" },
    Feat("Albums", "Media › Photos", "albums photo albums", PIco.PHOTO) { "albums/$it" },
    Feat("Photo search", "Media › Photos", "photo search smart", PIco.PHOTO) { "panel/$it/photos" },
    Feat("Camera (Nikon)", "Media › Photos", "camera nikon remote shutter wifi", PIco.CAMERA) { "camera/$it" },
    // 2026-11-28 owner: astrophotography and star spotting, fully offline (map, planner, star fix, camera extras)
    Feat("Astro / stargazing", "Media › Photos", "astro astronomy star starmap star map star chart sky chart stargazing astrophotography night sky planner moon twilight stars rough gps nikon intervalometer", PIco.STAR) { "astro/$it" },
    Feat("Extras store", "Settings › Look", "extras store themes looks presets shortcuts make theme share plugins add-ons", PIco.APPS) { "extras/$it" },
    Feat("Torrents on this phone", "Search and download torrents with the phone itself", "torrent torrents utorrent magnet nyaa download phone search anime manga films series seed", PIco.DOWNLOAD, false) { "phonetorrents" },
    Feat("Transfers", "Downloads and uploads", "transfers downloads uploads inbox coming in progress ready finished torrents queue to phone from phone server pause resume", PIco.DOWNLOAD, true) { "inbox/$it" },
    Feat("Movie downloads (Radarr)", "Media › Downloads", "radarr film request get movie", PIco.DOWNLOAD, true) { "arr/$it/radarr" },
    Feat("Series downloads (Sonarr)", "Media › Downloads", "sonarr series episodes tv shows", PIco.DOWNLOAD, true) { "arr/$it/sonarr" },
    Feat("Anime downloads", "Media › Downloads", "anime watcher episodes series download prowlarr qbittorrent", PIco.DOWNLOAD, true) { "animedownloads/$it" },
    Feat("Music downloads (Lidarr)", "Media › Downloads", "lidarr artist album", PIco.DOWNLOAD, true) { "arr/$it/lidarr" },
    Feat("Book downloads (LazyLibrarian)", "Media › Downloads", "lazylibrarian readarr ebook audiobook books download", PIco.DOWNLOAD, true) { "arr/$it/lazylibrarian" },
    Feat("Notes", "Media", "notes checklists cards drawings", PIco.NOTES) { "notes/$it" },
    Feat("Voice memos", "Media", "memos voice record transcript", PIco.MIC) { "memos/$it" },
    Feat("Ask your documents", "Media", "ask ai paperless notes question answer", PIco.CLAUDE, true) { "ask/$it" },
    Feat("Retro games", "Media", "retro roms bios saves retroid games", PIco.GAME) { "retro/$it" },
    Feat("Subtitles", "Media", "subtitles portuguese english srt", PIco.MOVIES, true) { "subtitles/$it" },
    Feat("Auto-subtitles", "Media", "autosubs whisper automatic subtitles", PIco.MOVIES, true) { "autosubs/$it" },
    Feat("Saved pages", "Media", "saved pages web article read later read it later to books epub", PIco.DOWNLOAD) { "pages/$it" },
    Feat("Kept on this phone", "Media", "downloaded offline phone kept", PIco.DOWNLOAD) { "downloaded" },
    Feat("Videos on this phone", "Media", "offline films series anime episodes no connection", PIco.MOVIES) { "offlinevideo/$it" },
    Feat("Find anything", "Media and Files", "find search inside everything content", PIco.FIND) { "find/$it" },
    // Locate
    Feat("Find my phone / watch / cards", "Home", "find phone watch locate lost map cards t1000 mesh tracker", PIco.LOCATE) { "locate" },
    // Files
    Feat("File manager", "Files", "files browse disks drives trash folders file manager usb ssd all files browse", PIco.FOLDER, true) { "files/$it" },
    Feat("Cloud folders", "Files", "cloud my files account all clouds every server storage", PIco.CLOUD) { "cloud/$it" },
    Feat("Drives and mirror (SafeBox)", "Files", "drives storage mirror safebox smart sleep disks space saver free space shrink compress torrent copies", PIco.DRIVE, true) { "storage/$it" },
    Feat("Convert and compress (file tools)", "Files", "convert pdf compress zip image video converter file tools file tools", PIco.EDIT, true) { "convert/$it" },
    Feat("Photo clean-up", "Files", "photos clean up near identical same twice blurry bad photos remove duplicates pictures", PIco.PHOTO, true) { "photoclean/$it" },
    Feat("Calendar", "Server", "calendar agenda events dates appointments reminders schedule month week timetable watch ics", PIco.CLOCK, true) { "calendar/$it" },
    Feat("Duplicates", "Files", "dupes duplicate files same duplicate films movies music copies", PIco.BOX, true) { "dupes/$it" },
    Feat("Share links", "Files", "share link public upload drop all shares links everyone every server", PIco.NET) { "shares/$it" },
    Feat("Auto-sync", "Files", "sync auto-sync phone folders camera backup", PIco.SYNC) { "sync/$it" },
    Feat("Send to Homelab", "Files", "send to share sheet upload", PIco.SEND) { "sendto" },
    Feat("Documents (Paperless)", "Files", "paperless documents scan pdf search inside", PIco.NOTES) { "panel/$it/documents" },
    Feat("Offline Vault (Kiwix)", "Files", "vault kiwix wikipedia offline zim maps", PIco.VAULT) { "url:8288" },
    // Server › Manager
    Feat("Devices and lockdown", "Server › Manager", "manager lockdown devices accounts drives ssh keys passwords pair", PIco.COMMAND, true) { "manager/$it" },
    Feat("Pair a device", "Server › Manager", "pair new device pairing words qr link add phone watch", PIco.PLUS, true) { "pairwords/$it" },
    Feat("Accounts", "Server › Manager", "accounts profiles users family login", PIco.BASE, true) { "accounts/$it" },
    Feat("SSH keys", "Server › Manager", "ssh keys remote shell access", PIco.TERMINAL, true) { "ssh/$it" },
    Feat("Passwords", "Server › Manager", "passwords secrets logins", PIco.PROTECT, true) { "passwords/$it" },
    Feat("Vault", "Server › Manager", "vault safe secrets passwords 2fa codes authenticator locked files private", PIco.VAULT, true) { "vault/$it" },
    Feat("Email", "Server", "email mail inbox gmail outlook newsletters unsubscribe reply write imap clean up", PIco.SEND, true) { "mail/$it" },
    Feat("Authenticator", "Server › Manager", "2fa two factor authenticator otp totp codes google authenticator verification code", PIco.VAULT, true) { "authenticator/$it" },
    Feat("Alert rules", "Server › Manager", "alert rules notifications email telegram whatsapp", PIco.CLOCK, true) { "alertrules/$it" },
    Feat("Ad blocking", "Server › Manager", "adguard protection ad blocker phone vpn dns ads blocklist", PIco.PROTECT, true) { "protect/$it" },
    Feat("Home & away", "Server › Manager", "home away presence leave arrive", PIco.LOCATE, true) { "homeaway/$it" },
    Feat("App updates", "Server › Manager", "app updates publish apk", PIco.DOWNLOAD, true) { "appupdates/$it" },
    Feat("Other servers", "Server › Manager", "servers add server switch", PIco.PLUS) { "add" },
    // Server › Downloads
    Feat("Torrents (qBittorrent)", "Server › Downloads", "qbittorrent torrent magnet seeding speed limit downloads", PIco.DOWNLOAD, true) { "downloads/$it" },
    Feat("Add a torrent", "Server › Downloads", "add torrent magnet file", PIco.PLUS, true) { "torrentadd" },
    Feat("All indexers (Prowlarr)", "Media › Downloads", "search all indexers prowlarr indexer all sites torrent find download", PIco.FIND, true) { "prowlarr/$it" },
    // Server › Health
    Feat("Status", "Server › Health", "status meters trends file health cpu memory temperature", PIco.PULSE) { "srv/$it/status" },
    Feat("Network", "Server › Health", "network internet speed test devices", PIco.NET) { "srv/$it/network" },
    Feat("Processes", "Server › Health", "processes cpu memory kill", PIco.LIST, true) { "procs/$it" },
    Feat("Logs", "Server › Health", "logs agent log errors", PIco.LIST, true) { "logs/$it" },
    Feat("Backups", "Server › Health", "backup restic snapshots pen restore backup report verification restore test", PIco.BOX, true) { "backups/$it" },
    Feat("Containers", "Server › Health", "docker containers start stop logs", PIco.BOX, true) { "srv/$it/containers" },
    Feat("Reports and tools", "Server › Health", "reports tools extra screens", PIco.LIST) { "tools/$it" },
    // Server › Automation
    Feat("Actions", "Server › Automation", "actions saved commands run job", PIco.BOLT) { "srv/$it/actions" },
    Feat("Schedule", "Server › Automation", "schedule automatic cron runs by themselves", PIco.CLOCK) { "srv/$it/schedules" },
    Feat("Edit actions", "Server › Automation", "edit actions new action", PIco.EDIT, true) { "actionsedit/$it" },
    // Server › Machines
    // Owner request 2026-11-21: a place to run small custom programs. Starts with the Voyager listening programs.
    Feat("Custom programs", "Server › Machines", "custom programs mini apps voyager golden record music listen", PIco.PROGRAM, true) { "programs/$it" },
    Feat("Local AI chat", "Server › Machines", "chat talk ask local ai llm ollama gaming pc model conversation assistant", PIco.CLAUDE) { "aichats/$it" },
    Feat("AI page", "Server › Machines", "ai local ai gaming pc gpu photo tags faces document search summaries projects claude ollama start everything", PIco.BOLT, true) { "ai/$it" },
    Feat("Gaming PC", "Server › Machines", "gaming pc wake on lan wol sunshine moonlight sleep", PIco.GAME, true) { "gamingpc/$it" },
    Feat("Other machines", "Server › Machines", "compute ai box ollama gpu", PIco.CHIP, true) { "compute/$it" },
    Feat("Screens", "Server › Machines", "screen vnc desktop remote browser", PIco.SCREEN) { "screens/$it" },
    // Server › Home
    Feat("Lights", "Server › Home", "lights lamps", PIco.BOLT) { "homelights/$it" },
    Feat("Surround sound", "Server › Home", "surround sound speakers room 3d distance calibration microphone chirp google home bluetooth multi output music", PIco.MUSIC, true) { "surround/$it" },
    Feat("Modules", "Server › Home", "home assistant modules cameras ring add-ons esphome", PIco.MODULES) { "modules/$it" },
    // Server › Control
    Feat("Terminal", "Server › Control", "terminal shell", PIco.TERMINAL) { "terminal/$it" },
    Feat("Claude", "Server › Control", "claude code session tmux ai", PIco.CLAUDE) { "srv/$it/claude" },
    Feat("Get apps", "Server › Control", "get apps install watch finder books gallery notes t1000", PIco.APPS) { "getapps/$it" },
    Feat("Apps & services", "Server › Control", "apps services web apps", PIco.APPS) { "srv/$it/apps" },
    Feat("Power use", "Server › Power and connection", "power use watts kwh electricity energy cost consumption usage", PIco.POWER) { "srv/$it/admin" },
    Feat("Power and connection", "Server › Control", "power wake sleep restart shut down off reconnect tunnel address wifi tailscale rename forget restart agent", PIco.POWER) { "srv/$it/admin" },
    // Server settings panels and the alert history now have their own icons and search entries.
    // 2026-11-22: these four were only reachable from the old Overview report wall; give each a real home first.
    Feat("Integrations", "Server settings", "integrations jellyfin adguard mqtt immich qbittorrent paperless stacks connections", PIco.CHIP, true) { "panel/$it/integrations" },
    Feat("History and trends", "Server › Health", "history trends metrics charts drive forecast anomalies", PIco.PULSE) { "panel/$it/history" },
    Feat("File health", "Server › Health", "file health sentinel bit rot checksum restore test", PIco.PROTECT, true) { "panel/$it/sentinel" },
    Feat("Weekly digest", "Server › Health", "weekly digest saves backups reading 7 days", PIco.CLOCK, true) { "panel/$it/digest" },
    Feat("AI features", "Server settings", "ai features ask documents switch where it runs ollama", PIco.AI, true) { "panel/$it/ai" },
    Feat("Security events", "Server settings", "security events duress sign-in cut sessions log", PIco.EVENT, true) { "panel/$it/security" },
    Feat("Tunnel rules", "Server settings", "tunnel rules cloudflare what may pass", PIco.TUNNEL, true) { "panel/$it/tunnel" },
    Feat("Name devices", "Server settings", "name devices phone watch rename", PIco.DEVICES, true) { "panel/$it/devices" },
    Feat("Setup checklist", "Server settings", "setup checklist pass fail configured", PIco.CHECK, true) { "panel/$it/setup" },
    Feat("Alerts inbox", "Server › Health", "alerts inbox history last 30 days warnings", PIco.ALERT) { "alertsinbox/$it" },
    // Settings
    Feat("App settings", "Settings", "settings look theme alerts notifications updates clipboard", PIco.GEAR) { "settings" },
    Feat("Guides", "Settings", "guide help how manual", PIco.LIST) { "guides" },
)

/** Icon for a server-driven settings panel; keeps the old gear only for panels without a name of their own. */
internal fun panelIcon(id: String) = when (id) {
    "ai" -> PIco.AI
    "clipboard" -> PIco.CLIPBOARD
    "security" -> PIco.EVENT
    "tunnel" -> PIco.TUNNEL
    "devices" -> PIco.DEVICES
    "setup" -> PIco.CHECK
    "quotes", "mangatext" -> PIco.BOOKS; "authors", "anilist" -> PIco.STAR; "sunrise" -> PIco.BOLT; "tvframe" -> PIco.PHOTO
    "phonebackup", "calllog", "contacts" -> PIco.SEND; "kicad", "parts" -> PIco.BOX; "uptime" -> PIco.PULSE; "catalogue" -> PIco.APPS
    "canary" -> PIco.PROTECT; "versions" -> PIco.CLOCK; "spare" -> PIco.STORAGE; "agenda" -> PIco.CLOCK
    else -> PIco.GEAR
}

/** Opens a feature: a bottom-bar section, a page on the server's LAN port in the browser, or an app screen. */
fun NavHostController.openFeature(ctx: android.content.Context, s: Server, f: Feat) {
    UseLog.opened(shortName(f))   // review 2 #8 learns what you open at which time of day
    val route = f.go(Uri.encode(s.id))
    when {
        route.startsWith("hub:") -> Hub.entries.firstOrNull { it.route == route.removePrefix("hub:") }?.let { toHub(it) }
        route.startsWith("act:") -> {
            val say = { m: String -> android.widget.Toast.makeText(ctx, m, android.widget.Toast.LENGTH_LONG).show() }
            kotlinx.coroutines.MainScope().launch {
                runCatching {
                    when (route.removePrefix("act:")) {
                        "wakepc" -> Repo.gpcWake(s.id)
                        "sleeppc" -> Repo.gpcSleep(s.id)
                        "nighton" -> Repo.torrentSettingsSet(s.id, org.json.JSONObject().put("night_only", true).put("night_from", 1).put("night_to", 8))
                        "nightoff" -> Repo.torrentSettingsSet(s.id, org.json.JSONObject().put("night_only", false))
                        else -> null
                    }
                }.onSuccess { say("Done: ${f.name}") }.onFailure { say("Could not: ${it.message}") }
            }
        }
        route.startsWith("url:") -> {
            val host = hostOf(s)
            if (host == null) android.widget.Toast.makeText(ctx, "Needs the home Wi-Fi address of ${s.name}", android.widget.Toast.LENGTH_LONG).show()
            // 2026-12-08: inside the app (InAppWeb.kt), not the browser
            else navigate("inweb/${Uri.encode(s.id)}/${route.removePrefix("url:")}?title=" + Uri.encode(f.name.substringBefore(" (")))
        }
        else -> { RecentOpened.push(f.name, route); navigate(route) }
    }
}

/** The approved box (preview "Version A, small boxes"): corner brackets, icon top-left, caps label that wraps
 * (never cut off), an optional amber count. Three to a row, all the same height. */
@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
@Composable
fun FrameTile(icon: String, label: String, modifier: Modifier = Modifier, count: String? = null, index: Int = 0, big: Boolean = false, onClick: () -> Unit) {
    val p = ThemeState.palette
    val ctx = LocalContext.current
    // 2026-11-22: hold any tile to pin it to Home (or take it off again)
    // review 2 #2: holding a tile opens a small sheet (Open / Pin to Home / About this) instead of pinning at once
    var sheet by remember { mutableStateOf(false) }
    val pin = { sheet = true }
    if (sheet) TileSheet(label, icon, onOpen = { sheet = false; onClick() }, onDismiss = { sheet = false })
    if (p.round) {   // 2.91 Calm / Tonal: a card with the icon top-left and the name at the bottom (Tonal: its own colour)
        val (bgc, ink) = if (p.tints.isNotEmpty()) ThemeState.tint(index) else p.surf to p.acc
        Column(modifier.height(112.dp).graphicsLayer { translationX = -Tilt.x * 5.dp.toPx(); translationY = Tilt.y * 4.dp.toPx() }   // idea 19
            .clip(RoundedCornerShape(p.radius.dp)).background(bgc.copy(alpha = minOf(bgc.alpha, .62f)))   // glass (2026-12-07)
            .combinedClickable(onLongClick = { Haptics.tap(); pin() }, onClick = { Haptics.tap(); onClick() }).padding(16.dp),
            verticalArrangement = Arrangement.SpaceBetween) {
            Row(verticalAlignment = Alignment.Top) {
                // 2026-12-08 (owner: "make the icons look way better"): the icon sits in a tinted badge with a soft glow
                // (picks A1/A2), sized up on the big tile instead of a bare 84 dp outline
                IconBadge(icon, ink, if (big) 62.dp else 40.dp)
                Spacer(Modifier.weight(1f))
                count?.takeIf { it.endsWith("%") }?.removeSuffix("%")?.toIntOrNull()?.let { TileRing(it, ink) }   // review 2 #13
            }
            Column {
                Text(label, fontSize = if (big) 20.sp else tileFont(label, 14f, 11.5f).sp, lineHeight = if (big) 24.sp else 17.sp, fontWeight = FontWeight.SemiBold, color = p.text, maxLines = 2, overflow = TextOverflow.Ellipsis)
                if (count != null && !count.endsWith("%")) Text(count, fontSize = 12.sp, color = ink)
                else if (count != null) Text(count, fontSize = 12.sp, color = p.mute)
            }
        }
        return
    }
    Panel(modifier.height(118.dp).combinedClickable(onLongClick = { Haptics.tap(); pin() }, onClick = { Haptics.tap(); onClick() })) {
        LineIcon(icon, p.acc, 24.dp, box = 24f)
        Spacer(Modifier.height(10.dp))
        Text(label.uppercase(), fontFamily = headFont, fontSize = 11.sp, lineHeight = 14.sp, letterSpacing = 1.5.sp,
            color = p.text, maxLines = 3, overflow = TextOverflow.Ellipsis)
        if (count != null) { Spacer(Modifier.height(4.dp)); Text(count, fontFamily = FontFamily.Monospace, fontSize = 12.sp, color = p.acc2) }
    }
}

/** Boxes, three to a row (the approved size). */
@Composable
fun CompactTiles(tiles: List<Triple<String, String, () -> Unit>>, counts: Map<String, String> = emptyMap()) {
    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        tiles.chunked(3).forEachIndexed { r, row ->
            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                row.forEachIndexed { c, (icon, label, go) -> FrameTile(icon, label, Modifier.weight(1f), counts[label], r * 3 + c + label.length, onClick = go) }
                repeat(3 - row.size) { Spacer(Modifier.weight(1f)) }
            }
        }
    }
}

/** The search bar: 2026-12-07 (owner: "make the search bar a bit more soft and round in edge") - a glass pill with a
 *  faint edge instead of the square outlined box. */
@Composable
fun HlSearchBar(value: String, onChange: (String) -> Unit, placeholder: String, onSearch: () -> Unit = {}) {
    val p = ThemeState.palette
    val pill = RoundedCornerShape(26.dp)
    Row(Modifier.fillMaxWidth().height(52.dp).clip(pill).background(p.surf.copy(alpha = .55f)).border(1.dp, p.line.copy(alpha = .35f), pill)
        .padding(horizontal = 18.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Icon(Icons.Default.Search, null, tint = p.mute, modifier = Modifier.size(20.dp))
        Spacer(Modifier.width(12.dp))
        Box(Modifier.weight(1f), contentAlignment = Alignment.CenterStart) {
            if (value.isEmpty()) Text(placeholder, color = p.mute, fontSize = 14.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            BasicTextField(value, onChange, Modifier.fillMaxWidth(), singleLine = true,
                textStyle = TextStyle(color = p.text, fontSize = 14.sp), cursorBrush = SolidColor(p.acc),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search), keyboardActions = KeyboardActions(onSearch = { onSearch() }))
        }
        if (value.isNotEmpty()) ClearX { onChange("") }
    }
}

/** 2026-12-17 (owner: "in the search bars over the app, add an x to remove all text"): the round ✕ every search box
 *  shows while it has text. */
@Composable
fun ClearX(onClear: () -> Unit) {
    val p = ThemeState.palette
    Box(Modifier.size(30.dp).clip(androidx.compose.foundation.shape.CircleShape).background(p.mute.copy(alpha = .18f))
        .clickable(onClickLabel = "Clear the search") { onClear() }, contentAlignment = Alignment.Center) {
        Icon(Icons.Default.Close, "Clear", tint = p.text, modifier = Modifier.size(16.dp))
    }
}

/** An OutlinedTextField for searching: the same box, plus [ClearX] while there is text (unless the caller has its own
 *  trailing icon). */
@Composable
fun SearchField(
    value: String,
    onValueChange: (String) -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    textStyle: TextStyle = androidx.compose.material3.LocalTextStyle.current,
    label: (@Composable () -> Unit)? = null,
    placeholder: (@Composable () -> Unit)? = null,
    leadingIcon: (@Composable () -> Unit)? = null,
    trailingIcon: (@Composable () -> Unit)? = null,
    keyboardOptions: KeyboardOptions = KeyboardOptions.Default,
    keyboardActions: KeyboardActions = KeyboardActions.Default,
    singleLine: Boolean = false,
    maxLines: Int = if (singleLine) 1 else Int.MAX_VALUE,
    shape: androidx.compose.ui.graphics.Shape = androidx.compose.material3.OutlinedTextFieldDefaults.shape,
    colors: androidx.compose.material3.TextFieldColors = androidx.compose.material3.OutlinedTextFieldDefaults.colors(),
) {
    androidx.compose.material3.OutlinedTextField(value, onValueChange, modifier, enabled = enabled, textStyle = textStyle,
        label = label, placeholder = placeholder, leadingIcon = leadingIcon,
        trailingIcon = trailingIcon ?: if (value.isNotEmpty()) ({ Box(Modifier.padding(end = 6.dp)) { ClearX { onValueChange("") } } }) else null,
        keyboardOptions = keyboardOptions, keyboardActions = keyboardActions, singleLine = singleLine, maxLines = maxLines,
        shape = shape, colors = colors)
}

/** What the Home pill says about the connection (owner 2026-11-29: say *how* it is connected, and say
 *  "connecting" / "reconnecting" instead of a red "not reachable" while the first probe is still running).
 *  tone: 0 good, 1 working on it, 2 down. Pure, so it is JVM-testable. */
internal data class ConnState(val label: String, val tone: Int)

internal fun connState(link: Link?, route: String?, recovering: Boolean): ConnState = when {
    link == null -> ConnState("connecting…", 1)
    recovering -> ConnState("reconnecting…", 1)
    link.online -> when (route) {
        BigRoute.LAN -> ConnState("home Wi-Fi", 0)
        BigRoute.TS -> ConnState("Tailscale", 0)
        BigRoute.TUNNEL -> ConnState("tunnel · slower", 1)
        else -> ConnState("online", 0)
    }
    else -> ConnState("not reachable", 2)
}

/** The small coloured connection chip on Home's status panel. */
@Composable
private fun ConnChip(state: ConnState) {
    val p = ThemeState.palette
    val c = when (state.tone) { 0 -> p.good; 1 -> p.warn; else -> p.bad }
    Row(Modifier.clip(RoundedCornerShape(50)).background(c.copy(alpha = 0.16f)).padding(horizontal = 9.dp, vertical = 3.dp),
        verticalAlignment = Alignment.CenterVertically) {
        Box(Modifier.size(6.dp).background(c, androidx.compose.foundation.shape.CircleShape))
        Spacer(Modifier.width(6.dp))
        Text(state.label, fontSize = 11.sp, color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

/** Home's status panel: name, uptime, then CPU / temperature / memory / disk free as numbers with thin bars. */
@Composable
fun HomeStatusPanel(s: Server, ov: Overview, online: Boolean, onClick: () -> Unit) {
    val p = ThemeState.palette
    val alerts = AlertHides.visible(s.id, ov.alerts).size + ov.pendingAccess.size
    val links by Repo.links.collectAsState()
    val routes by Repo.api.routes.collectAsState()
    // re-evaluate the short "reconnecting…" window without waiting for the next link change
    var nowTick by remember { mutableStateOf(System.currentTimeMillis()) }
    LaunchedEffect(links[s.id]?.recovering) { while (links[s.id]?.recovering == true) { delay(1_000); nowTick = System.currentTimeMillis() } }
    val conn = connState(links[s.id], routes[s.id], links.isRecovering(s.id, nowTick))
    val dotColor = when { conn.tone == 2 -> p.bad; conn.tone == 1 -> p.warn; alerts == 0 -> p.good; else -> p.warn }
    val age = Repo.overviewAge(s.id)
    // 2026-12-19: connected, but the numbers are old (they once stood still for hours): say so instead of showing them as new
    val fresh = age == 0L || System.currentTimeMillis() - age < 180_000
    val lastKnown = if (age > 0) "last known ${agoShort(age)} ago" else "last known"
    if (p.round) {   // 2.93 design A / C: name + "up 3 h · all good", then four plain numbers (no bars, no spaced capitals)
        val tonal = p.tints.isNotEmpty()
        val (bgc, ink) = if (tonal) ThemeState.tint(0) else p.surf to p.acc
        Column(Modifier.fillMaxWidth().clip(RoundedCornerShape(p.radius.dp)).background(bgc.copy(alpha = minOf(bgc.alpha, OrbitColors.frostAlpha))).clickable(onClick = onClick).padding(18.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                ServerPulseDot(dotColor, if (online) ov.cpu.toFloat() else 0f)
                Spacer(Modifier.width(10.dp))
                Text(s.name, fontSize = 17.sp, fontWeight = FontWeight.SemiBold, color = p.text, modifier = Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text(if (online && fresh) "up " + uptimeLabel(ov.uptime) + if (alerts == 0) " · all good" else " · $alerts to check" else lastKnown, fontSize = 13.sp, color = if (tonal) ink else p.mute)
            }
            ConnChip(conn)
            if (online) PowerStrip(s.id)   // 2026-12-08 (owner): power use in the Home status
            val d = ov.mainDisk
            val free = d?.takeIf { it.total > 0 }?.let { bytesLabel(it.total * (100 - it.percent) / 100).split(" ") }
            Row {
                @Composable fun num(v: String, unit: String, label: String) = Column(Modifier.weight(1f)) {
                    Row(verticalAlignment = Alignment.Bottom) {
                        Text(v, fontSize = 24.sp, lineHeight = 29.sp, fontWeight = FontWeight.SemiBold, color = p.text)
                        Text(unit, fontSize = 13.sp, color = p.mute, modifier = Modifier.padding(start = 1.dp, bottom = 3.dp))
                    }
                    Text(label, fontSize = 12.sp, color = p.mute)
                }
                num("${ov.cpu}", "%", "CPU")
                num(ov.temp?.toString() ?: "–", "°", "Temp")
                num("${ov.mem}", "%", "Memory")
                num(free?.getOrNull(0)?.substringBefore(",")?.substringBefore(".") ?: "–", free?.getOrNull(1)?.take(1) ?: "", "Free")
            }
        }
        return
    }
    @Composable fun bar(frac: Float) = Box(Modifier.fillMaxWidth().padding(top = 6.dp).height(4.dp).background(p.line)) {
        Box(Modifier.fillMaxWidth(frac.coerceIn(0f, 1f)).height(4.dp).background(p.acc))
    }
    @Composable fun metric(label: String, value: String, unit: String, frac: Float?, m: Modifier) = Column(m) {
        Text(label.uppercase(), fontSize = 10.sp, letterSpacing = 1.8.sp, color = p.mute, fontFamily = headFont)
        Spacer(Modifier.height(4.dp))
        Row(verticalAlignment = Alignment.Bottom) {
            Text(value, fontFamily = FontFamily.Monospace, fontSize = 20.sp, color = p.text)
            Text(unit, fontFamily = FontFamily.Monospace, fontSize = 11.sp, color = p.mute, modifier = Modifier.padding(start = 3.dp, bottom = 2.dp))
        }
        if (frac != null) bar(frac)
    }
    Panel(onClick = onClick) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(8.dp).background(dotColor, androidx.compose.foundation.shape.CircleShape))
            Spacer(Modifier.width(10.dp))
            Text(s.name.uppercase(), fontFamily = headFont, fontSize = 15.sp, letterSpacing = 2.5.sp, color = p.text, modifier = Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(if (online && fresh) "up " + uptimeLabel(ov.uptime) else lastKnown, fontFamily = FontFamily.Monospace, fontSize = 11.sp, color = p.mute)
        }
        Spacer(Modifier.height(8.dp))
        ConnChip(conn)
        if (online) PowerStrip(s.id)   // 2026-12-08 (owner): power use in the Home status
        Spacer(Modifier.height(14.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(14.dp)) {
            metric("CPU", "${ov.cpu}", "%", ov.cpu / 100f, Modifier.weight(2f))
            metric("Temp", ov.temp?.toString() ?: "–", "°C", ov.temp?.let { it / 100f }, Modifier.weight(1f))
        }
        Spacer(Modifier.height(14.dp))
        val d = ov.mainDisk
        Row(horizontalArrangement = Arrangement.spacedBy(14.dp)) {
            metric("Memory", "${ov.mem}", "%", ov.mem / 100f, Modifier.weight(1f))
            if (d != null && d.total > 0) {
                val free = d.total * (100 - d.percent) / 100
                val (num, unit) = bytesLabel(free).split(" ").let { (it.getOrNull(0) ?: "") to (it.getOrNull(1) ?: "") }
                metric("Disk free", num, unit, (100 - d.percent) / 100f, Modifier.weight(1f))
            } else Spacer(Modifier.weight(1f))
            val alerts = AlertHides.visible(s.id, ov.alerts).size + ov.pendingAccess.size
            metric("Needs you", "$alerts", if (alerts == 1) "item" else "items", null, Modifier.weight(1f))
        }
    }
}

/** Search-result boxes: where the feature lives, small, above its name.
 *  2026-12-06 (owner: "the long-press menu to pin a tile to Home isn't working in the search bar"): hold a result for
 *  the same Open / Pin to Home sheet as the tiles. */
@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
@Composable
private fun ResultTiles(hits: List<Feat>, open: (Feat) -> Unit) {
    val p = ThemeState.palette
    var sheetFor by remember { mutableStateOf<Feat?>(null) }
    sheetFor?.let { f -> TileSheet(f.name, f.icon, onOpen = { sheetFor = null; open(f) }, onDismiss = { sheetFor = null }) }
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        hits.chunked(2).forEach { row ->
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                row.forEach { f ->
                    Panel(Modifier.weight(1f).clip(RoundedCornerShape(ThemeState.palette.radius.dp))
                        .combinedClickable(onLongClick = { Haptics.tap(); sheetFor = f }, onClick = { Haptics.tap(); open(f) })) {
                        LineIcon(f.icon, p.acc, 22.dp, box = 24f)
                        Spacer(Modifier.height(6.dp))
                        Text((Menu.whereIs(f.name) ?: f.where).uppercase(), fontSize = 9.5.sp, color = p.acc, letterSpacing = 1.2.sp)
                        Lbl(f.name, color = p.text)
                    }
                }
                repeat(2 - row.size) { Spacer(Modifier.weight(1f)) }
            }
        }
    }
}

private val SPACES = Regex("\\s+")

/** Matches every word; a word in the name counts more than one in the extra search words. */
fun searchFeatures(q: String, isManager: Boolean): List<Feat> {
    val words = q.lowercase().split(SPACES).filter { it.isNotBlank() }
    if (words.isEmpty()) return emptyList()
    return FEATURES.filter { isManager || !it.manager }.mapNotNull { f ->
        var score = 0
        for (w in words) score += when {
            f.nameLow.contains(w) -> 3
            f.moreLow.contains(w) -> 1
            Fuzzy.matches(w, f.name) -> 2            // 2026-11-23: typos ("qbitorent", "machnes")
            Fuzzy.matches(w, f.words) -> 1
            else -> return@mapNotNull null
        }
        score to f
    }.sortedByDescending { it.first }.map { it.second }
}

/** One thing the command palette can do straight away (J4): matched by words, run with one tap. */
internal class PaletteAction(val label: String, val words: String, val run: suspend (Server) -> String)

internal val PALETTE_ACTIONS = listOf(
    PaletteAction("Pause all downloads", "pause stop downloads torrents qbittorrent") { s ->
        Repo.callAny(s.id, "POST", "/v1/torrents/all/pause", JSONObject()); "Downloads paused" },
    PaletteAction("Resume all downloads", "resume start downloads torrents qbittorrent") { s ->
        Repo.callAny(s.id, "POST", "/v1/torrents/all/resume", JSONObject()); "Downloads resumed" },
    PaletteAction("Wake the gaming PC", "wake gaming pc computer power on") { s -> Repo.gpcWake(s.id); "Wake-up sent" },
    PaletteAction("Run heavy work now (1 hour)", "heavy work encode now override") { s ->
        Repo.callAny(s.id, "POST", "/v1/assistant/presence/override", JSONObject().put("minutes", 60)); "Heavy work allowed for an hour" },
    PaletteAction("Pause the assistant", "pause assistant stop helping quiet") { s ->
        Repo.callAny(s.id, "POST", "/v1/assistant/settings", JSONObject().put("paused", true)); "Assistant paused" },
    PaletteAction("Resume the assistant", "resume assistant helping back") { s ->
        Repo.callAny(s.id, "POST", "/v1/assistant/settings", JSONObject().put("paused", false)); "Assistant is back" },
)

internal fun matchPaletteActions(q: String): List<PaletteAction> {
    val words = q.lowercase().split(Regex("\\s+")).filter { it.length > 1 }
    if (words.isEmpty()) return emptyList()
    return PALETTE_ACTIONS.filter { a -> words.all { w -> (a.label + " " + a.words).lowercase().contains(w) } }
}

/** A question (a "?" or a question word first) goes to the assistant rather than the feature list. */
internal fun looksLikeQuestion(q: String): Boolean {
    val t = q.trim().lowercase()
    return t.endsWith("?") || Regex("^(what|how|when|where|which|who|why|can|could|do|does|is|are|remind|remember|show|tell)\\b").containsMatchIn(t)
}

/** The feature search (Home, Server) is also the command palette and the assistant's chat (J4, owner pick 2026-12-02):
 *  type a word to find features, tap an action to run it, or ask a question and the assistant answers right below. */
@Composable
fun FeatureSearch(s: Server, nav: NavHostController, isManager: Boolean) {
    val ctx = LocalContext.current
    val scope = androidx.compose.runtime.rememberCoroutineScope()
    var q by rememberSaveable(s.id) { mutableStateOf("") }
    var asking by remember(s.id) { mutableStateOf(false) }
    var note by remember(s.id) { mutableStateOf<String?>(null) }
    HlSearchBar(q, { q = it; note = null }, "Search, run an action, or ask…")
    note?.let { Lbl(it, color = ThemeState.palette.acc) }
    if (q.isNotBlank()) {
        val hits = remember(q, isManager) { searchFeatures(q, isManager) }
        val actions = if (isManager) matchPaletteActions(q) else emptyList()
        actions.forEach { a ->
            ListRow(a.label, "Run now", onClick = { scope.launch { note = runCatching { a.run(s) }.getOrElse { it.message ?: "Failed" }; q = "" } })
        }
        if (isManager && (looksLikeQuestion(q) || (hits.isEmpty() && actions.isEmpty()))) {
            ListRow("Ask the assistant", "“${q.trim().take(60)}”", onClick = { asking = true })
        }
        if (hits.isNotEmpty()) ResultTiles(hits) { nav.openFeature(ctx, s, it); q = "" }
        else if (actions.isEmpty() && !isManager) Lbl("No feature called “$q”. On Media and Files the search bar looks inside your files.", color = ThemeState.palette.mute)
    }
    if (asking && isManager) AssistantAskBox(s.id, nav) { asking = false }
}

/** Find anything as a search bar (Media, Files): Enter opens Find anything with the words already typed. */
@Composable
fun FindBar(s: Server, nav: NavHostController, hint: String) {
    var q by rememberSaveable(s.id) { mutableStateOf("") }
    fun go() { nav.navigate("find/" + Uri.encode(s.id) + "?q=" + Uri.encode(q.trim())); q = "" }
    HlSearchBar(q, { q = it }, hint) { if (q.isNotBlank()) go() }
}

/** The server in focus, whether this phone is a manager there, and which features it lacks. */
@Composable
internal fun rememberHubState(): Triple<Server?, Boolean, Set<String>> {
    val servers by Repo.servers.collectAsState()
    val links by Repo.links.collectAsState()
    val missing by Features.missing.collectAsState()
    val s = Focus.resolve(servers, links)
    // 2026-11-23 (owner: tabs "take a second to load"): the manager answer is remembered per server, so a tab opens
    // with its final tiles at once instead of drawing the short list and then jumping when the server answers.
    var isManager by remember(s?.id) { mutableStateOf(s?.let { ManagerCache.get(it.id) } ?: false) }
    LaunchedEffect(s?.id) {
        s?.let { srv -> runCatching { Repo.managerState(srv.id)?.optBoolean("is_manager") == true }.getOrNull()?.let { m ->
            isManager = m; ManagerCache.put(srv.id, m) } }
    }
    return Triple(s, isManager, s?.let { missing[it.id] } ?: emptySet())
}

internal fun tilesFor(names: List<String>, isManager: Boolean, open: (Feat) -> Unit): List<Triple<String, String, () -> Unit>> =
    names.mapNotNull { n -> FEATURES.firstOrNull { it.name == n } }.filter { isManager || !it.manager }
        .map { f -> Triple(f.icon, f.name.substringBefore(" (").substringBefore(" /"), { open(f) }) }

/** Media: everything you watch, read, listen to or keep. Search bar = Find anything. */
@Composable
fun MediaHub(nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val ctx = LocalContext.current
    val (s, isManager, _) = rememberHubState()
    PageRefresh(s?.id) { Column(Modifier.fillMaxSize()) {
        HlHeader("Homelab // Media", "Media")
        if (s == null) { NoServerYet { nav.navigate("add") }; return@Column }
        ServerPicker(servers, s)
        val open: (Feat) -> Unit = { nav.openFeature(ctx, s, it) }
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            FindBar(s, nav, "Find anything: films, series, books, photos…")
            // the preview's "Continue": what you are part-way through (Jellyfin resume), posters with a progress bar
            var resume by remember(s.id) { mutableStateOf<List<org.json.JSONObject>>(emptyList()) }
            var counts by remember(s.id) { mutableStateOf<Map<String, String>>(emptyMap()) }
            LaunchedEffect(s.id) {
                // Review PHONE-04: the three reads are independent - ask them together.
                kotlinx.coroutines.coroutineScope {
                    val jr = async { runCatching { Repo.jfResume(s.id)?.optJSONArray("items").objects().take(6) }.getOrNull() }
                    val bk = async { runCatching { Repo.libraryListOrNull(s.id, "books")?.size }.getOrNull() }
                    val mu = async { runCatching { Repo.libraryListOrNull(s.id, "music")?.size }.getOrNull() }
                    jr.await()?.let { resume = it }
                    val c = mutableMapOf<String, String>()
                    bk.await()?.let { c["Books"] = "$it" }
                    mu.await()?.let { c["Music"] = "$it" }
                    counts = c
                }
            }
            if (resume.isNotEmpty()) {
                GroupLbl("Continue")
                resume.chunked(3).forEach { row ->
                    Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        row.forEach { it2 ->
                            Column(Modifier.weight(1f).clickable { nav.navigate("movies/" + Uri.encode(s.id)) }) {
                                Poster(s.id, it2, Modifier.fillMaxWidth().aspectRatio(2f / 3f))
                                HlProgress((it2.optDouble("played_pct", 0.0) / 100).toFloat())
                                Text(it2.optString("series").takeIf { x -> x.isNotBlank() && x != "null" } ?: it2.optString("name"),
                                    fontSize = 12.sp, maxLines = 1, overflow = TextOverflow.Ellipsis, color = ThemeState.palette.text)
                            }
                        }
                        repeat(3 - row.size) { Spacer(Modifier.weight(1f)) }
                    }
                }
            }
            GroupLbl("Library")
            CompactTiles(tilesFor(listOf("Movies", "Series", "Anime", "YouTube", "TV & console", "Music", "Books", "Audiobooks", "Manga", "Photos", "Kept on this phone"), isManager, open), counts)
            GroupLbl("Get · keep · ask")
            CompactTiles(tilesFor(listOf("Transfers", "Movie downloads (Radarr)", "Series downloads (Sonarr)", "Anime downloads", "Music downloads (Lidarr)", "Book downloads (LazyLibrarian)",
                "Notes", "Voice memos", "Ask your documents", "Saved pages"), isManager, open))
            GroupLbl("Photos")
            CompactTiles(tilesFor(listOf("People (faces)", "Albums", "Photo search", "Camera (Nikon)", "3D splats"), isManager, open))
            GroupLbl("Tools")   // 2.93 (owner): file tools in the Library / Media page
            CompactTiles(tilesFor(listOf("Convert and compress (file tools)", "Duplicates", "File manager"), isManager, open))
            GroupLbl("Extras")
            CompactTiles(tilesFor(listOf("Retro games", "Subtitles", "Auto-subtitles"), isManager, open))
        }
    }
    }  // PageRefresh
}

/** Manga: opened from Media › Library (no bottom-bar button, owner request 2026-11-21). Downloaded series,
 *  one tile each, plus the auto-follower. The `mangahub` route is kept so old shortcuts still work. */
@Composable
fun MangaHub(nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val (s, _, _) = rememberHubState()
    Column(Modifier.fillMaxSize()) {
        if (s == null) { HlHeader("Homelab // Manga", "Manga"); NoServerYet { nav.navigate("add") }; return@Column }
        ServerPicker(servers, s)
        MangaScreen(Uri.encode(s.id), nav, embedded = true)
    }
}

/** Files: drives, file tools, sharing. Search bar = Find anything. */
@Composable
fun FilesHub(nav: NavHostController) {
    val servers by Repo.servers.collectAsState()
    val ctx = LocalContext.current
    val (s, isManager, _) = rememberHubState()
    PageRefresh(s?.id) { Column(Modifier.fillMaxSize()) {
        HlHeader("Homelab // Files", "", lead = s?.let { sv -> { ServerPicker(servers, sv, inline = true) } })
        if (s == null) { NoServerYet { nav.navigate("add") }; return@Column }   // 2026-12-08: pill in the header row
        val open: (Feat) -> Unit = { nav.openFeature(ctx, s, it) }
        Column(Modifier.weight(1f).verticalScroll(hubScroll("fileshub")).padding(horizontal = 16.dp).padding(bottom = 16.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)) {
            FindBar(s, nav, "Find anything: inside every drive and document…")
            // 2026-12-07 (pick 24): smart folders - the server sorts, nothing is moved
            if (isManager) ChipRow { SMART_FOLDERS.forEach { (k, label) -> HlChip(label, false) { FilesStart.pending = Loc.Smart(k); nav.navigate("files/" + Uri.encode(s.id)) } } }
            // 2026-12-06 (idea 6, owner pick): each disk as a tile with how full it is; nearly full ones show in the accent
            val ovs by Repo.overviews.collectAsState()
            val disks = ovs[s.id]?.disks.orEmpty().filter { !it.mount.startsWith("/boot") && !it.mount.startsWith("/run/media") }
            if (disks.isNotEmpty()) Row(Modifier.fillMaxWidth().sideScroll(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                disks.forEach { d ->
                    val name = d.label
                    val warn = d.percent >= 90
                    Panel(Modifier.width(132.dp)) {
                        Text(name, fontSize = 13.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        Spacer(Modifier.height(6.dp))
                        HlProgress(d.percent / 100f)
                        Spacer(Modifier.height(4.dp))
                        Text("${d.percent}% full" + if (d.total > 0) " · ${d.total / 1_000_000_000} GB" else "", fontSize = 11.sp,
                            color = if (warn) ThemeState.palette.acc else ThemeState.palette.mute)
                    }
                }
            }
            GroupBody(s, "files", nav, isManager)   // 2026-12-20: Menu.kt
            Lbl("Network drives: \\\\${hostOf(s) ?: "server"}\\Homelab, \\Public, \\SafeBox (login in the server's credentials file)", color = ThemeState.palette.mute)
        }
    }
    }  // PageRefresh
}

/** Home's "Yours" boxes: the things used most, one tap away. The old Quick actions moved in here once. */
@Composable
fun HomeYours(s: Server, nav: NavHostController, isManager: Boolean,
              actions: List<Action> = emptyList(), toast: (String) -> Unit = {}) =
    HomePinned(s, nav, isManager, actions, toast)


/** Home's "Continue" row (review 2, #3): the real cover, poster or chapter art, a progress bar and what is left -
 * the book or audiobook being read aloud, recent books and manga chapters, and Jellyfin's films and episodes. */
internal class ContinueCard(val title: String, val line: String, val route: String, val pct: Float,
                           val manga: Boolean = false, val cover: (() -> android.graphics.Bitmap?)? = null, val art: @Composable (Modifier) -> Unit)

/** Home's Continue cards survive a LazyColumn item leaving the screen: the row shows the last good answer at once
 *  and refreshes behind it, instead of vanishing and loading slowly every time you scroll back to the top. */
internal object ContinueCache {
    private val byServer = HashMap<String, List<ContinueCard>>()
    fun get(id: String): List<ContinueCard> = byServer[id].orEmpty()
    fun put(id: String, cards: List<ContinueCard>) { if (cards.isNotEmpty()) byServer[id] = cards }
}

/** The manga setting lives in the shared books state; read the phone's copy too so the first frame is already right. */
private fun showMangaInContinue(id: String): Boolean = ContinuePrefs.stored(id)

@Composable
fun HomeContinue(s: Server, nav: NavHostController) {
    val p = ThemeState.palette
    val playingKey by ReadAloud.bookKey.collectAsState()
    val playingTitle by ReadAloud.title.collectAsState()
    var cards by remember(s.id) { mutableStateOf(ContinueCache.get(s.id)) }
    var refreshing by remember(s.id) { mutableStateOf(cards.isEmpty()) }
    var showManga by remember(s.id) { mutableStateOf(showMangaInContinue(s.id)) }
    LaunchedEffect(s.id, playingKey) {
        refreshing = true
        val out = mutableListOf<ContinueCard>()
        val enc = Uri.encode(s.id)
        // Review PHONE-04: reading state, books, manga and Jellyfin resume are fetched at the same time,
        // and the list mapping runs off the main thread.
        val stateJob = async { runCatching { Repo.booksState(s.id) }.getOrNull() }
        val booksJob = async(kotlinx.coroutines.Dispatchers.Default) {
            runCatching { Repo.libraryList(s.id, "books").map(LibItem::of).associateBy { it.id } }.getOrDefault(emptyMap()) }
        val mangaJob = async { runCatching { Repo.mangaLibrary(s.id) }.getOrNull() }
        // 2026-11-30 (owner): "New" is local server state, so it is cheap. A freshly downloaded chapter with no
        // reading position belongs here too, not only chapters that have already been opened.
        val mangaStateJob = async { runCatching { Repo.mangaState(s.id) }.getOrNull() }
        val resumeJob = async { runCatching { Repo.jfResume(s.id) }.getOrNull() }
        val state = stateJob.await()
        val st = state?.optJSONObject("pos")
        // A server prefs object missing this key must not flip a saved OFF back to ON.
        showManga = ContinuePrefs.resolve(state?.optJSONObject("prefs"), showMangaInContinue(s.id))
        val books = booksJob.await()
        playingKey?.takeIf { it.startsWith(s.id + "|") }?.let { k ->
            val b = books[k.substringAfter("|")]
            out += ContinueCard(playingTitle, "Listening now", "read/$enc/books/" + Uri.encode(k.substringAfter("|")), 0f) { m ->
                if (b != null) BookCover(s.id, b, m) else Box(m.background(p.acc)) }
        }
        st?.keys()?.asSequence()?.mapNotNull { k -> st.optJSONObject(k)?.let { k to it } }?.sortedByDescending { it.second.optLong("at") }?.take(3)
            ?.forEach { (k, v) -> books[k]?.let { b -> if (out.none { it.route.endsWith(Uri.encode(k)) }) {
                val f = v.optDouble("f", 0.0).toFloat()
                // 2026-12-07 (picks 21, 32): time left at your own pace and when you will finish
                val pace = ReadingPace.label("${s.id}|$k", f)
                out += ContinueCard(b.title, (if (b.hasAudio) "Audiobook" else "Book") + " · ${(f * 100).toInt()}%" + (pace?.let { " · $it" } ?: ""),
                    "read/$enc/books/" + Uri.encode(k), f) { m -> BookCover(s.id, b, m) }
            } } }
        if (showManga) runCatching {
            val mangaShelf = mangaJob.await()?.optJSONArray("series").objects().orEmpty()
            val newest = st?.keys()?.asSequence()?.mapNotNull { k -> st.optJSONObject(k)?.let { k to it } }
                ?.sortedByDescending { it.second.optLong("at") }?.take(3)?.toList().orEmpty()
            // thousands of chapters: look for these three only, off the main thread
            val found = kotlinx.coroutines.withContext(kotlinx.coroutines.Dispatchers.Default) {
                val wanted = newest.map { it.first }.toSet()
                val hits = HashMap<String, Pair<JSONObject, JSONObject>>()
                for (ms in mangaShelf) for (c in ms.optJSONArray("items").objects()) {
                    val iid = c.optString("iid")
                    if (iid in wanted && iid !in hits) hits[iid] = ms to c
                }
                hits
            }
            newest.forEach { (k, v) -> found[k]?.let { (ms, c) ->
                    // one card per series: the newest chapter only (two chapters of one manga showed twice)
                    if (out.none { it.route.contains(Uri.encode(k)) || it.title == ms.optString("title") }) {
                        val f = v.optDouble("f", 0.0).toFloat()
                        val mkey = ms.optString("mid").ifBlank { ms.optString("id") }
                        val title = ms.optString("title_en").ifBlank { ms.optString("title") }
                        out += ContinueCard(title, "Manga · Ch ${c.optString("chapter")}",
                            "read/$enc/manga/${Uri.encode(k)}?series=${Uri.encode(mkey)}", f, true, { ImageCache.peek("manga-${s.id.take(8)}-$mkey") }) { m ->
                            MangaCover(s.id, mkey, title, m) }
                    }
                } }
            // A chapter the follower just saved has no book position. Show it as a new chapter, still one tap away.
            ContinueManga.recent(mangaStateJob.await(), mangaShelf).forEach { r ->
                if (out.none { it.route.contains(Uri.encode(r.iid)) || it.title == r.title }) {
                    out += ContinueCard(r.title, r.line,
                        "read/$enc/manga/${Uri.encode(r.iid)}?series=${Uri.encode(r.mid)}", 0f, true) { m ->
                        MangaCover(s.id, r.mid, r.title, m) }
                }
            }
        }
        runCatching { resumeJob.await()?.optJSONArray("items").objects().take(3).forEach { j ->
            val series = j.optString("series").takeIf { it.isNotBlank() && it != "null" }
            val f = (j.optDouble("played_pct", 0.0) / 100).toFloat()
            out += ContinueCard(series ?: j.optString("name"), (if (series != null) j.optString("name") else "Film") + " · ${(f * 100).toInt()}%", "movies/$enc", f,
                cover = { j.optString("image").takeIf { it.isNotBlank() && it != "null" }?.let { Posters.peek(s.id, it, 300) } }) { m ->
                Poster(s.id, j, m) }
        } }
        val fresh = out.take(8)
        ContinueCache.put(s.id, fresh)
        if (fresh.isNotEmpty()) cards = fresh  // a failed refresh must not blank a row we already had
        refreshing = false
        out.firstOrNull()?.let { Widgets.setContinue(Repo.app, it.title, it.line, (it.pct * 100).toInt(), it.route, runCatching { it.cover?.invoke() }.getOrNull()) }
    }
    val shown = if (showManga) cards else cards.filterNot { it.manga }
    if (shown.isEmpty() && !refreshing) return
    // idea 11 (2026-12-07): one glass card, a bar per thing you are part-way through, newest first; the posters follow
    if (shown.isNotEmpty()) Panel(Modifier.livingEdge(panelShape())) {   // pick 47: the card you are on
        PanelHead("Continue", null, small = true)
        shown.take(4).forEach { c ->
            Row(Modifier.fillMaxWidth().clickable { nav.navigate(c.route) }.padding(vertical = 4.dp), verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                c.art(Modifier.width(34.dp).aspectRatio(2f / 3f).clip(RoundedCornerShape(6.dp)))
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                    Text(c.title, fontSize = 13.sp, fontWeight = FontWeight.Medium, color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    HlProgress(c.pct.coerceIn(0f, 1f))
                    Text(c.line, fontSize = 11.sp, color = p.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
        }
    }
    if (shown.size > 4) Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Row(Modifier.sideScroll(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            shown.drop(4).forEach { c ->
                Column(Modifier.width(112.dp).clickable { nav.navigate(c.route) }, verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    c.art(Modifier.fillMaxWidth().aspectRatio(2f / 3f).clip(RoundedCornerShape(12.dp)))
                    if (c.pct > 0f) HlProgress(c.pct.coerceIn(0f, 1f))
                    Text(c.title, fontSize = 13.sp, fontWeight = FontWeight.Medium, color = p.text, maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text(c.line, fontSize = 11.sp, color = p.mute, maxLines = 1, overflow = TextOverflow.Ellipsis)
                }
            }
        }
    }
}


/** The long-press sheet of a tile (review 2, #2). */
@OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)
@Composable
fun TileSheet(label: String, icon: String, onOpen: () -> Unit, onDismiss: () -> Unit) {
    val ctx = LocalContext.current
    val p = ThemeState.palette
    val feat = FEATURES.firstOrNull { shortName(it) == label || it.name == label }
    androidx.compose.material3.ModalBottomSheet(onDismissRequest = onDismiss, containerColor = p.surf) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 20.dp).padding(bottom = 28.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                LineIcon(icon, p.acc, 26.dp, box = 24f)
                Spacer(Modifier.width(12.dp))
                Text(label, fontSize = 18.sp, fontWeight = FontWeight.SemiBold, color = p.text)
            }
            feat?.let { Text("In " + it.where + (if (it.manager) " · managers only" else ""), fontSize = 12.sp, color = p.mute) }
            Spacer(Modifier.height(8.dp))
            val pinned = isHomePinned(label)
            listOf("↗  Open" to onOpen,
                (if (pinned) "📌  Take off Home" else "📌  Pin to Home") to { TilePins.toggleLabel(label); onDismiss() },
            ).forEach { (t, go) ->
                Text(t, fontSize = 16.sp, color = p.text, modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp))
                    .clickable { Haptics.tap(ctx); go() }.padding(vertical = 14.dp, horizontal = 4.dp))
            }
            TilePeek(label, onDismiss)   // 2026-12-22 (QoL 4)
            feat?.let { Text("Search words: " + it.words, fontSize = 12.sp, color = p.mute, modifier = Modifier.padding(top = 6.dp)) }
        }
    }
}


/** A small progress ring for a tile's number (review 2, #13). */
@Composable
fun TileRing(pct: Int, color: Color) {
    val track = ThemeState.palette.surf2
    androidx.compose.foundation.Canvas(Modifier.size(26.dp)) {
        val st = androidx.compose.ui.graphics.drawscope.Stroke(width = 3.dp.toPx(), cap = androidx.compose.ui.graphics.StrokeCap.Round)
        drawArc(track, 0f, 360f, false, style = st)
        drawArc(color, -90f, 360f * pct.coerceIn(0, 100) / 100f, false, style = st)
    }
}


/** Whether this device is a manager on each server, remembered between screens and app starts. */
internal object ManagerCache {
    private val mem = HashMap<String, Boolean>()
    private fun sp() = Repo.app.getSharedPreferences("manager_cache", android.content.Context.MODE_PRIVATE)
    fun get(id: String): Boolean = mem[id] ?: sp().getBoolean(id, false).also { mem[id] = it }
    fun put(id: String, v: Boolean) { if (mem[id] != v) { mem[id] = v; sp().edit().putBoolean(id, v).apply() } }
}


/** Idea 6 (2026-12-07): the server's dot breathes - slowly when idle, faster as CPU load rises (still when offline). */
@Composable
fun ServerPulseDot(color: Color, cpuPct: Float) {
    val period = (2600 - (cpuPct.coerceIn(0f, 100f) * 20f)).toInt().coerceAtLeast(500)
    val t = androidx.compose.animation.core.rememberInfiniteTransition(label = "pulse")
    val k by t.animateFloat(0f, 1f, androidx.compose.animation.core.infiniteRepeatable(
        androidx.compose.animation.core.tween(period), androidx.compose.animation.core.RepeatMode.Reverse), label = "k")
    // k is read while drawing, so the breathing never recomposes Home
    Box(Modifier.size(18.dp).drawBehind { if (cpuPct > 0f) drawCircle(color.copy(alpha = .35f * (1 - k)), (5 + 4 * k).dp.toPx()) },
        contentAlignment = Alignment.Center) {
        Box(Modifier.size(10.dp).background(color, androidx.compose.foundation.shape.CircleShape))
    }
}
