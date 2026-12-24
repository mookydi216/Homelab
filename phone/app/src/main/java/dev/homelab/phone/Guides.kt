package dev.homelab.phone

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.navigation.NavHostController

/** One guide topic. In `body`, a line starting with "# " is a heading and "- " a bullet; a blank line separates paragraphs. */
class Guide(val group: String, val title: String, val blurb: String, val body: String)

val GUIDES = listOf(
    Guide("Start", "Getting started", "Pair the app, find your way around",
        """# What Homelab is
Homelab is a small program on your PC (the server) and apps that talk to it: this phone app, the watch, and small separate apps for Notes, Books and Claude. Everything between them is encrypted, at home over Wi-Fi and away from home through the tunnel.
# Pair this phone
- On the PC, run pair.bat (or the pairing screen) to get five pairing words. A manager phone can also show them: Server > People and devices > Pair a device.
- In the app: Add server, pick your PC (or Or add by address), type or paste the words. Tap the words on the manager's screen to copy them.
# The five tabs
- Home: your server at a glance, what needs you, the assistant's "For now" ideas and your pinned tiles under "Yours". The search bar finds any feature.
- Watch: Films, Series, Anime, YouTube and Games (PC games, retro games through RomM).
- Read: Books, Manga and Music. Each keeps what you saved on the phone for offline use.
- Files: drives, photos, cloud folders, share links, documents, Locked files (manager phones only).
- Server: everything about the server in groups: how it is going, computers and files, AI and messages, safety, house and hobbies, and setting up.
- Long-press a tab for its three most used places.
# Can't find something?
Type it in the search bar on Home or Server: "torrent", "admin keys", "pair", "wake", "backup". Each result says where it lives (for example Server › Security) and opens it.
# Managers and accounts
A manager device can approve sign-ins, see the manager tools and change settings. Other people use an account (made by a manager) with only the permissions it was given."""),
    Guide("Start", "Home and your pinned tiles", "Your server at a glance",
        """# Home
Each server shows whether it is online, CPU, memory and disk, and any alerts. Tap a server to open its Status screen.
# Yours
The tiles under YOURS are the shortcuts you use most. Anything you had under Quick actions was moved here once, so it is still one tap away. Long-press a feature tile and choose "Pin to Home" to add it.
- A saved server action on Yours runs straight away, and asks first if it was set to confirm.
# Alerts
Disk nearly full, a device blocked, a sign-in waiting for your OK, a file waiting for approval, a receive link paused. Managers can Allow or Deny sign-ins, files and paused links right from the alert."""),
    Guide("Media", "Notes", "Cards, checklists, pictures, handwriting",
        """# Notes
Read > More > Notes (or the Homelab Notes app, which has its own pairing). Notes open as cards, in a grid or a list, newest first; pinned notes stay on top.
- Search finds words in any note.
- New note: the first line is the title. The toolbar gives bold, italic, heading, bullet list and checklist.
- Open a note to read it; tick checklist boxes right there. Tap the text to edit.
- Pictures: the picture button adds a photo from the phone; the pen button opens a handwriting sheet (finger or pen, colours, thickness, undo) and adds your drawing as a picture. Pictures need a connection to the server.
- Pin, colour (8 colours), share as text and delete are under the three dots.
# Offline and sync
Notes are kept on the phone, so they open and edit with no connection. Sync (top bar) sends changes up and brings new notes down, and happens by itself when you open or leave a note. If one note changed in two places, the server's version is kept as a second note ending in (other copy), so nothing is lost. A dot on a card means it is not on the server yet.
# On the PC
The same notes are in the browser UI (Notes), kept in the notes folder next to config.toml as plain .md files."""),
    Guide("Media", "Books", "epub, mobi, azw3, pdf, comics",
        """# Books
Read > Books. The list comes from the book folders the server knows about (see Server guide > Library folders).
- Reads epub, mobi, azw and azw3, fb2, txt, pdf and comic archives (cbz, zip) natively. djvu, rar and cbr are converted by the server first.
- Copy-protected (DRM) Kindle files and very old Kindle compression cannot be read natively; those open in the web reader if it can.
- Dark mode, text size, contents, bookmarks and search. Your place is saved on the server, so another device picks up where you stopped.
- Tap the screen to show or hide the controls.
# Listen to a book (epub, fb2, txt)
The speaker button (🔊) in a book's toolbar reads it aloud, using your phone's own text-to-speech - no internet needed for this part. It skips pictures automatically and, when it can tell, skips things that are not the story (title pages, a preface, copyright, "about the author") - this is a best-effort guess, so an odd paragraph may slip through. Listening shares the same saved place as reading, so you can switch between them and pick up where you left off either way.
- Aa > 🔊 Reading voices to pick and test a voice for the narrator, and (optional) separate male and female voices it tries to use for characters' dialogue when it can tell who's speaking.
- The same screen can ask the server to make a smart AI reading plan for that book (needs Ollama set up on the server - Server guide > AI reading plans): it does the same job with a small AI model instead of guesses, usually catching more of what should be skipped and more of the dialogue."""),
    Guide("Media", "Movies and music", "Streamed from your PC, or downloaded from YouTube",
        """# Movies and music
Watch > Films or Series, and Read > Music. Files are read from the server in pieces, so seeking works at home and through the tunnel.
- Movies remember where you stopped.
- Music keeps playing when you leave the screen and goes on down the list.
- The folders come from the server's library settings (Server guide > Library folders). Tap Rescan after adding files.
# Download from YouTube
Watch > YouTube: paste the link. The server downloads the video in the background and adds it to your Movies library when done - you can leave the screen while it downloads, just check back later. Needs ffmpeg installed on the server (winget install ffmpeg on Windows)."""),
    Guide("Media", "Photos and Files", "Your cloud",
        """# Files
Files > Cloud folders is your personal cloud on the server: folders, upload, download, rename, trash with restore, and share links. With more than one server paired, the screen has an All servers switch.
# Photos
Files > Photos (or the Homelab Gallery app) shows the gallery grouped by month, with a viewer you can step through and a photo editor (crop, rotate, filters, size and format). Auto-sync can back up the camera roll.
# Share links
In Files, share a file or folder: pick how many days it works (1 to 30), an optional password and an optional download limit, then send the link. Removing the link stops it at once. All links are under Files > Share links; a manager can switch to All accounts and, with more than one server paired, All servers."""),
    Guide("Media", "Saved pages", "Share a link and the server keeps the page",
        """# How
In your browser (or any app) tap Share and choose Homelab. The server downloads that page itself and keeps a self-contained copy: scripts and frames are removed, style sheets and pictures are put inside it.
# Reading
Read > More > Saved pages lists them, with search. Open one to read it offline from the server; scripts are off. Delete removes it.
# Limits
Only public websites are saved (the server will not fetch addresses on your own network). Pages up to about 16 MB. A link to a file (zip, program) is not a page: save it to Files instead. For Tor/.onion pages, use Screens > Tor browser: those are kept in the server's Downloads/Tor Browser folder."""),
    Guide("Media", "Camera and Screens", "Nikon camera, the PC screen",
        """# Camera
Files > Camera (Nikon) controls a Nikon camera over Wi-Fi: live view, shutter, focus and downloading pictures to your cloud. It has only been tried with a simulated camera so far; the Nikon D5500 itself is untested.
# Screens
Server > Machines > Screens shows the PC's screen, a test machine, a remote browser or Tor browser. Tap the Tor chip to start its small container, then see and control it like any other screen. Paste a web or .onion link and choose Save page, Bookmark or Download file: pages, files and bookmarks stay in the server's Downloads/Tor Browser folder, never in a media library. The PC screen needs the screen server installed once (Server guide)."""),
    Guide("Locate", "Find my watch", "See where the watch is",
        """# Locate
The Locate tab shows where your watch last reported, on a map, and can make it ring or share a fresh position.
- The watch shares its position only when the Homelab watch app is allowed to.
- Boost asks the watch for position more often for a while; Silence stops a ringing watch."""),
    Guide("Server", "Server: sections, power and connection", "Control the PC",
        """# Power
Wake (Wake-on-LAN), Sleep, Restart and Off. Restart and Off ask first.
Find them under Server > Server settings > Power and connection, with Reconnect, the tunnel address, rename and forget.
# How is it going
Health (status, network, containers, logs, backups), Alerts and the morning Briefing.
# Computers and files
Machines (gaming PC, screens, terminal, programs), Storage and Downloads.
# Ask and talk
AI, the Assistant, and Messages (email and WhatsApp).
# Safety
Passwords (logins, 2FA codes, locked files), Security (unknown devices, lockdown, ad blocking) and People and devices (accounts, pairing, names).
# House and hobbies
Smart home, Games, 3D, Maps and stars, and the Tor browser.
# Set up
Server settings, Automation (actions and schedule), Updates and This app."""),
    Guide("Server", "Actions on the server", "Add your own commands",
        """# Actions
An action is one PowerShell (Windows) or bash (Linux) command run on the server. On a manager phone: Server > Automation > Edit actions. Give it a name, the command, and whether to ask first or run in the background.
- Actions listed in the server's config.toml show up too but are changed there.
- Actions you had on Home are now pinned under Yours. Run or change them from Server > Automation > Actions."""),
    Guide("Server", "Protection (domain blocker)", "Ads and trackers, anywhere",
        """# What it does
Protection is a DNS-only VPN on this phone. Name lookups go to your server, which blocks ad, tracker and malware domains from a list and answers the rest. Nothing else is routed through it.
# Using it
Server > Security > Ad blocking, switch it on, accept Android's VPN prompt. Managers also see the numbers, can update the list, pause blocking, and add their own rules.
- Something not working? Tap a blocked name in the list to never block it.
- If the server is slow or unreachable, lookups fall back to a public resolver so the phone never loses the internet because of Protection.
- Homelab's own traffic is kept out of the VPN so it can always find its server."""),
    Guide("Server", "Receive links", "People send you files",
        """# Receive link
Files > Receive link (or Files > Share links): people who have the link can only send you files, never see yours. Each file is virus-scanned. Documents, text, pictures, audio and video arrive at once; anything else (programs, archives) waits for a manager's OK, which shows its name, type and size.
# Limits
- Days: 1, 7, 30, or Never expires.
- Pause after a limit (optional): after N files and/or N MB or GB the link pauses. A manager gets an alert on Home: Allow unlocks it (counters start again), Deny deletes the link. Without a limit it is unlimited.
- A password can be added."""),
    Guide("Server", "Accounts, managers and sign-in", "Who can do what",
        """# Manager devices
A manager can approve sign-ins and files, see everyone's links, and change settings. Make a device a manager under Server > Security > Devices and lockdown.
# Accounts
Server > People and devices > Accounts creates accounts with a password and permissions (cloud, notes, books, camera, Claude and more) and an optional storage limit. Small apps (Notes, Books, Claude) sign in to an account unless their device is a manager.
- The owner account is named like the web sign-in username (default admin). It is created when the web password is saved under Server > Passwords > Web UI.
# Browser sign-in
Signing in to the web UI from a browser shows an Allow / Deny alert on a manager phone."""),
    Guide("Server", "Get apps and updates", "Install and update from your server",
        """# Get apps
Server > This app > Get apps lists the apps your server offers (Homelab, Notes, Books, Claude) and what is installed on this phone. Tap Download and install. The first time, Android asks you to allow installs from Homelab, then to confirm.
# Updates
New versions appear as Update available at the top. With automatic updates on (Settings > App updates) they install on Wi-Fi by themselves. A manager can pass a new app on to everyone: Server > Updates > App updates."""),
    Guide("Server", "Server guide: install and files", "The program on your PC",
        """# Install (Windows)
Run the installer (Setup Homelab Server). It copies the server to C:\ProgramData\HomelabAgent, starts it as a service, makes a tunnel, and shows the pairing words. config.toml in that folder holds the settings; restart the agent after editing it.
# Updating the server
Server > Updates > App updates > Choose the release zip sends a new version to the server, which updates itself and rolls back if the new one does not start.
# Where things are
- config.toml: settings (actions, apps, library folders, DNS lists).
- notes, pages, cloud: the folders for notes, saved pages and each account's files.
- apps: the app installers your devices download.
- agent.log: what the server is doing, for troubleshooting."""),
    Guide("Server", "Server guide: tunnel and network", "Reaching the server",
        """# At home
The phone finds the PC on your Wi-Fi by its address and talks to it directly.
# Away from home
A Cloudflare tunnel gives the server a public address (for example https://home.example.com). The app uses it whenever the PC is not reachable on Wi-Fi. A named tunnel keeps the same address; a quick tunnel gets a new one each time the agent restarts.
- Edit tunnel address (server menu) if it changes.
- Reconnect starts the connection over: it looks for the PC on Wi-Fi and learns the tunnel.
# If the IP of the PC changes
The app finds it again by scanning your Wi-Fi, so a changed home address needs nothing from you."""),
    Guide("Server", "Server guide: library folders", "Where books, movies and music come from",
        """# Library folders
In config.toml add a [library] section with folders on the PC:
- movies = ["D:/Movies"]
- music = ["D:/Music"]
- books = ["D:/Books"]
Restart the agent, then tap Rescan in the app. New files in those folders appear after a rescan. Books can be epub, mobi, azw3, pdf, fb2, txt, cbz, and djvu or rar (converted when the converter tools are installed).
# Disk space
Check the Disk meter on Home: a nearly full drive stops downloads and saved pages."""),
    Guide("Server", "Server guide: antivirus and screen sharing", "How to turn them on",
        """# Antivirus
There is nothing to switch on in the app. The server scans every file that arrives (uploads, receive links, downloads) and deletes infected ones.
- On Windows it uses Windows Defender, which is already there: keep Defender on and up to date in Windows Security.
- To use ClamAV instead, install it (winget install ClamAV.ClamAV, or sudo apt install clamav clamav-daemon on Linux) so clamscan or clamdscan is on the PATH, then restart the agent. ClamAV is used first when both exist.
- If no scanner is found, files are still accepted and the server only warns, so check the agent log if you expect scanning.
- Books and notes you upload are scanned too. An infected file is refused with "the virus scan stopped that file".
# Screen sharing (PC screen)
- On the PC, run screen-setup.ps1 once as administrator: right-click Start, Terminal (Admin), then powershell -ExecutionPolicy Bypass -File screen-setup.ps1 from the Homelab folder. On Linux run screen-setup.sh.
- It installs TightVNC for this PC only, saves its password in the agent's config.toml under [screen], restarts the agent and checks that the screen server answers. The installer also offers this step.
- If TightVNC was installed by an older run without the password being saved, the script reinstalls it with a new password.
- Then open Server > Machines > Screens in the app, or Screens > PC screen in the web UI, and sign in. The phone can see and control the screen.
- If Screens says the PC screen server is not running, run screen-setup.ps1 again and restart the agent.
# Other things that start the same way
- Linux test machine: install QEMU, set [vm] iso = "C:/isos/debian.iso" in config.toml, restart, then Screens > Linux machine > Start.
- Claude chat: Claude Code must be logged in on the PC (claude = true in config.toml). Restart the agent after changing config.toml."""),
    Guide("Server", "Server guide: AI reading plans", "A local model that reads books better",
        """# What it needs
Install Ollama (ollama.com) on the server PC, then pull a small model from a command line there, e.g. ollama pull llama3.2:3b. Nothing is sent anywhere else - the model runs on that PC only.
# Turning it on
Nothing to switch on: once Ollama is running, the "Make a smart AI reading plan" button in a book's 🔊 Reading voices screen works. A [reading_plan] section in config.toml can change the model or point at Ollama on a different PC on your network (model, ollama_url) - restart the agent after editing it.
# If the PC is tight on disk or CPU
A model needs real disk space (even a small one is a few GB) and runs faster with more CPU cores; an old or nearly-full PC may not have room. Point ollama_url at a different, less constrained machine on your network instead of installing Ollama on the server itself, or just skip this - the phone's own on-device guesses (no AI, no setup) still skip pictures and try to catch non-story text and dialogue voices on their own, only less reliably."""),
    Guide("Server", "Server guide: security", "Keeping it safe",
        """- Everything between the apps and the server is encrypted (AES-256-GCM) with a key made at pairing.
- Too many wrong passwords block a device until a manager unblocks it.
- Receive links scan every file for viruses and hold anything risky for a manager.
- Saved pages only fetch public websites.
- Strict lockout can refuse new devices; managers approve everything sensitive.
- Keep the signing key (Homelab-signing) safe: apps signed with another key cannot update over each other."""),
    Guide("Server", "Troubleshooting", "When something does not work",
        """# The app will not connect
- Check the server is on (Home shows online) and open the tunnel address in a browser: it should answer.
- If Protection is on, turn it off once and reconnect; update to the newest app.
- Reconnect (Server > Server settings > Power and connection) learns the tunnel again.
# Pairing fails
- Words are single use and last 10 minutes: get new ones. Paste them rather than typing.
- Add by address needs the server address (tunnel) and the words.
# An update downloads but does not install
Android must allow installs from the app (Settings > App updates), and then you confirm the install. Update the small apps to the newest version.
# Sign-in says wrong profile or password
The account may not exist. A manager can add it under Server > People and devices > Accounts, or save the web password again to create the owner account."""),
    Guide("Start", "Find a feature, find anything", "Two search bars",
        """# Find a feature (Home, Server)
The search bar on Home and Server knows every screen of the app, also by other words: "qbittorrent", "torrent", "magnet", "admin keys", "ssh", "pair", "wake", "lights", "backup". Each result box says where the feature lives, so next time you know the way.
# Find anything (Watch, Read, Files)
On Watch, Read and Files the search looks inside your things instead: film and series names, book text, audiobooks, photo tags, notes, documents and file names on every drive. Type and press Search (or Find)."""),
    Guide("Media", "Homelab Gallery", "Photos as their own app",
        """# What it is
A small separate app, like Homelab Books: it opens straight on your photos (by month, with the editor), albums, people (faces) and photo search, with camera upload and auto-sync. Install it from Server > This app > Get apps.
# In the Homelab app
Files > Photos opens the same gallery, so nothing is lost if you don't install it."""),
    Guide("Files", "Files: drives and file tools", "Everything on the server's disks",
        """# Drives
File manager shows every drive: your cloud, the server disk, the fast SSD, the Safe box (kept on two drives), USB sticks while plugged in, and the offline Vault.
# File tools
Convert and compress (PDF, images, video, zip), Duplicates, Documents (Paperless: search inside scans), Share links (public links and upload drops), Auto-sync (phone folders to the server) and Send to Homelab (from any app's Share menu).
# Network drives
On a Windows or Linux computer at home: \\192.168.1.50\Homelab (your cloud), \Public and \SafeBox. The login is in the server's credentials file."""),
    // 2026-12-07: guides for what changed in December
    Guide("Start", "New looks and gestures", "Picks from Orbit Picks II and III",
        """# Gestures
- Two fingers down anywhere: quiet for an hour. Downloads are held (a longer hold you set stays on) and only security alerts reach the phone. Home also has a Hush chip.
- Focus mode (Home chip or the command bar) hides the dock and everything floating. Tap the pill at the top to leave.
- Touch the sky: nearby stars brighten and drift away.
- In a film's peek card, swipe the cover up if you liked it, down if not. The assistant learns from it.
# Home
- A strip of your devices (phone, watch, dongle, server) with battery and state.
- Stories: new chapters and episodes. Tap a circle, then tap the sides to move through them.
- On this day: photos from today's date in past years. Swipe the stack.
- Today's timeline: alerts, reading and what you kept on the phone today.
- Bento: your first pinned tile is big. Use Arrange to move tiles.
# Watch and Read
- Watch > Week: what comes out each day this week.
- The next episode shows a ring counting down. Skip recap and Skip intro stay.
- Manga reader > Panels: zooms from panel to panel. Tap the sides to move, double tap for the whole page.
- Books and Continue show the time left at your own pace and when you will finish; a manga series shows its chapters left.
- Audiobook sleep timer is a ring that empties. Shake the phone to add 10 minutes.
- Turn the phone sideways while music plays for the big ambient player.
# Files
Smart folders under the search bar: Recent, Big files, Screenshots, PDFs, This week. Nothing is moved.
# Look (Settings > Theme and colours, Sky and effects)
Ink and paper look, icon style (line, duotone, filled), the sky as your wallpaper, and switches for each extra: holographic covers, colour bleed glass, focus blur, cover glow, living edge, liquid dock, book type in Read, weather and real sun in the sky, lamp light, comet progress bars, touch stars, bento Home, cinematic Watch hero and constellations."""),
    Guide("Start", "When the server is away or offline", "Keep reading and watching without it",
        """# Before it goes offline
- Manga: Read > Manga > ⬇ Save Reading offline copies every unread chapter of the series you tagged Reading. A series' page also has Save all offline.
- Books: open a book once and it stays on the phone (Read > More sets how many).
- Films and episodes: open one and tap Keep on phone.
- Trip reading (Server > Assistant > Out & home) keeps a pack of unread chapters topped up by itself.
# While it is offline
Every tab shows what is on this phone, with a note at the top. Manga only lists the chapters really saved here.
# Phone hotspot
When the server uses your phone's hotspot, what the phone copies from the server goes over the hotspot itself and does not use mobile data."""),
    Guide("Server", "Server Wi-Fi and holding downloads", "Change the network from the app",
        """# Join another Wi-Fi
Server > Health > Network > Server Wi-Fi. Tap Find networks, pick one and type its password, or use Type a name. The other saved networks are kept and the server joins whichever is in range. If it loses its connection, the old settings come back by themselves after about a minute.
- The first time only, on the server: sudo sh ~/homelab/tools/wifi/on-4g-setup.sh (it also pauses the server's own system updates; resume-updates.sh turns them back on).
# Hold downloads
The Hold downloads switch on the same page stops everything big: manga, books, subtitles, updates, model downloads. WhatsApp, alerts, the AI and the home network keep working. It stays on until you switch it off.
# Name devices
Tap any device in the Network list and give it a name."""),
    Guide("Server", "WhatsApp", "Alerts and the assistant in your own chat",
        """# Link it
Server > Messages > WhatsApp: type your number and enter the code in WhatsApp > Linked devices.
# Talk to the assistant
Write in your "Message yourself" chat and start the message with ! (for example "!movie night" or "!idea: a lamp that follows the sun"). Messages without ! are left alone. The assistant answers there; its messages start with 🤖. A ! message that isn't a question or command is filed: links, notes, ideas, to-dos, diary lines. Ask "send me the dentist invoice", "link to the holiday photos", "what did you do today", "movie night".
# Alerts
Server > Alerts > Alert rules > WhatsApp: new alerts arrive in the same chat. Tap Test to check. Quiet hours apply.
# Clipboard
Clipboard > To WhatsApp sends one copied item to the chat."""),
    Guide("Media", "Manga", "Following, reading, offline, random",
        """# Reading
Continue opens the next unread chapter. Next chapter keeps your reading direction.
# Random
🎲 Random picks any series with an unread chapter. Read or archived series, and series with nothing left to read, are skipped.
# Sources
Search shows every site at once; the series page's Where to read marks each site's translation quality (best translation, good translation, basic scans) and picks the best-translated site that is up to date.
- A chapter that a site serves as one tiny placeholder picture is no longer saved; it is tried again later.
# Import list
Manga, Anime, Films and Books each have an Import list button: paste titles, one per line, and the server finds and sets them up."""),
    Guide("Files", "Locked files", "Encrypted, manager phones only",
        """# Where
Server > Passwords > Locked files (manager phones only). Other devices don't see it.
# Fingerprint
Unlock once with your password and answer Yes to "Open with your fingerprint next time?". After that the fingerprint prompt opens by itself. Adding a new fingerprint to the phone turns it off until you type the password once more.
# Locking
It locks itself after 15 minutes without use, or tap Lock now."""),
    Guide("Server", "Assistant", "Six tabs instead of one long page",
        """- Today: what needs you and what it did, with Undo.
- Learned: habits, nightly notes, rules and memory.
- Out & home: places, trip reading, travel pack, errands, presence, to-dos, week plan, diary, sleep.
- Server care: space, backups and restore tests, incidents, logs, firmware, screen recall.
- Tools: flashcards, class recorder, ideas, parts, games, soundscapes.
- Rules: what it may do by itself.
# Continue reading
"Do it" on a Continue reading idea opens that title."""),
    Guide("Media", "Games and RomM", "PC games and retro games",
        """# Retro games
Watch > Games > Play: tap a game and it opens right in the app, already signed in to RomM. Saves go back to your handhelds.
# PC games
Downloading games show their percent and time left on the tile."""),
    Guide("Server", "Lights", "Your own smart lights",
        """Server > Smart home > Lights > Find lights on this network finds Govee (turn on LAN Control for each light in the Govee Home app), WiZ, Yeelight (turn on LAN control in the Yeelight app) and Shelly lights. Tap Add. Other brands join through Home Assistant.
The server has to be on the same Wi-Fi as the lights."""),
    Guide("Server", "Screen recall", "Find what was on a screen",
        """Server > AI > Screen recall. The settings scroll away so the pictures fill the screen; tap a picture and pinch to zoom.
This phone is only recorded while someone uses it: no new pictures of an idle home screen. Pictures upload on home Wi-Fi or Tailscale."""),
    Guide("Server", "Clipboard", "Copy on one device, paste on another",
        """Files > Clipboard history. A week of history, kept across restarts. Send this phone's clipboard, or type or paste something to send. Search old items. Each item says what it is (link, code, phone, email). Pin keeps it forever; To WhatsApp sends it to your chat."""),
    Guide("Server", "Email", "Your mailboxes, read and tidied by the server",
        """# Add a mailbox
Server > Messages > Email: type your address and an app password (the screen says where your provider makes one: Gmail, Outlook, iCloud, Yahoo, SAPO or any IMAP mail). The server checks the login before keeping it; the password never comes back to a phone.
# Everyday
Inbox, Unread, People, Newsletters and Starred. Swipe right to archive, left to delete. Tap to read; Reply, Star, Mark unread and Unsubscribe are at the top. Write sends from that address. Search looks in senders, subjects and text.
# Clean up
Shows who fills your inbox. Unsubscribe uses the sender's own unsubscribe link; Archive all and Delete all act on every message from that sender."""),
    Guide("Server", "Authenticator (2FA codes)", "Use Homelab instead of Google Authenticator",
        """# Add an account
On the site choose "authenticator app". Point your phone's camera at the QR code and tap the otpauth link it shows: Homelab opens with it filled in. Or tap Add account and paste the key.
# Codes
Server > Passwords > 2FA codes. Tap a code to copy it (cleared from the clipboard after 30 seconds). The ring shows the seconds left.
# Safe and offline
The codes live in your password vault, encrypted with your passphrase before they leave the phone. A copy stays on the phone, so codes work while the server is away. Unlock with your fingerprint after the first time.
# Moving from another app
Most authenticator apps can show each account's QR or key again ("export" or "transfer"); scan or paste them here. Keep the old app until every account works here."""),
    Guide("Server", "Passwords", "Homelab instead of Google or Samsung Pass",
        """# Turn the suggestions on
Server > Passwords > Suggest passwords in apps and websites. Android then asks to make Homelab the password service; choose Homelab. In Chrome also open Settings > Autofill services > Autofill using another service.
# Using it
Tap a name or password field. Homelab offers only the logins saved for that site or app and asks for your fingerprint. When you sign in somewhere new it offers to save it. 2FA codes are offered too.
# Bring your passwords in
Export them from Google, Samsung Pass, Bitwarden, 1Password or Firefox, then press Bring passwords in. Delete the exported file afterwards: it is not protected.
# If you forget the passphrase
Nobody can reset it, not even the server. Make a Recovery sheet now and keep the paper somewhere safe.
# On the computer
Homelab Desktop has the same vault under Passwords, and an add-on for Chrome, Edge and Firefox. It locks itself after 5 minutes."""),
    Guide("Server", "NFC tags", "Hold the phone to a tag to start something",
        """# Make one
Settings > Shortcuts > NFC tags. Choose what it should do, then hold an empty tag (NTAG213 or better) to the back of the phone.
# Safe
The tag only holds a number. What it does is kept on this phone, so it does nothing on another phone. The phone must be unlocked."""),
    Guide("Server", "3D printer", "Anycubic Vyper",
        """# Connect it
The Vyper has no network. Put OctoPrint or Klipper on a small computer and connect it to the printer's USB port. Then open Server > 3D > 3D printer and fill in its address and key.
# What you get
Progress, pause and stop; the camera is looked at every minute, and a print that clearly failed three times in a row is paused; filament left is counted per spool.
# Models
Server > 3D > 3D models shows your STL, 3MF and G-code files with pictures."""),
    Guide("More", "The watch", "Homelab on your wrist",
        """# Watch app
The Homelab watch app shows server status, alerts and quick actions, and lets you approve sign-ins. It pairs the same way as the phone.
# Watch Finder
A small phone app that only shows where the watch is. It has its own restricted key."""),
)

/** The guides: topics grouped, tap one to read it. */
@Composable
fun GuidesScreen(nav: NavHostController) {
    var open by rememberSaveable { mutableStateOf<String?>(null) }
    var q by rememberSaveable { mutableStateOf("") }
    val current = GUIDES.firstOrNull { it.title == open && q.isBlank() }
    // 2026-12-08 (owner: "back inside guides takes me back to Settings instead of the last guide page"): the phone's
    // back gesture had no handler here, so it left the whole page. Back now steps back through the guides you opened.
    val history = androidx.compose.runtime.saveable.rememberSaveable(saver = androidx.compose.runtime.saveable.listSaver<androidx.compose.runtime.snapshots.SnapshotStateList<String>, String>(
        save = { it.toList() }, restore = { androidx.compose.runtime.mutableStateListOf(*it.toTypedArray()) })) { androidx.compose.runtime.mutableStateListOf<String>() }
    fun goBack() { open = history.removeLastOrNull() }
    androidx.activity.compose.BackHandler(enabled = current != null) { goBack() }
    Column(Modifier.fillMaxSize()) {
        HlBackHeader(current?.title ?: "Guides", { if (current != null) goBack() else nav.popBackStack() }, kicker = "Settings // Guides")
        Column(Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(horizontal = 16.dp).padding(bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp)) {
            // 2026-11-22: one search over every guide's title, blurb and text, like Settings' search.
            HlSearchBar(q, { q = it; if (it.isNotBlank()) open = null }, "Search guides: pairing, tunnel, backup…")
            if (current == null) {
                val terms = q.trim().lowercase().split(Regex("\\s+")).filter { it.isNotEmpty() }
                val shown = if (terms.isEmpty()) GUIDES else GUIDES.filter { g ->
                    val text = (g.group + " " + g.title + " " + g.blurb + " " + g.body + " " + (listOf(g.title, g.blurb) + g.body.split("\n").map { it.removePrefix("# ").removePrefix("- ") }).joinToString(" ") { Lang.tr(it) }).lowercase()
                    terms.all { text.contains(it) }
                }
                Lbl(if (terms.isEmpty()) "How everything works: the app, the server and troubleshooting."
                    else "${shown.size} guide${if (shown.size == 1) "" else "s"} matching “${q.trim()}”.")
                if (shown.isEmpty()) Lbl("Try a shorter word, for example “pair”, “tunnel” or “books”.", color = ThemeState.palette.mute)
                shown.groupBy { it.group }.forEach { (group, items) ->
                    GroupLbl(group)
                    items.forEach { g -> ListRow(g.title, g.blurb, onClick = { open?.let { history.add(it) }; open = g.title }) }
                }
            } else {
                current.body.split("\n").forEach { line ->
                    when {
                        line.startsWith("# ") -> GroupLbl(line.drop(2))
                        line.startsWith("- ") -> Text("•  " + Lang.tr(line.drop(2)), fontSize = 14.sp, lineHeight = 21.sp, modifier = Modifier.padding(start = 6.dp, top = 2.dp))
                        line.isBlank() -> {}
                        else -> Text(line, fontSize = 14.sp, lineHeight = 21.sp, modifier = Modifier.padding(top = 2.dp))
                    }
                }
            }
        }
    }
}
