HOMELAB PC HELPER - for the gaming PC (Windows)
================================================

What it does
------------
- The Homelab server can WAKE the gaming PC, see if it is in use, and put it to SLEEP
  when nobody has used it for a while (default 45 minutes; you can change it or switch it off).
  It never sleeps the PC while you play, while Moonlight is streaming, while the GPU is busy
  or while the server is using it.
- One button in the phone app ("Gaming PC"): wake the PC, start Sunshine, open Moonlight.
- The PC's graphics card does the heavy AI work for the server when the PC is on:
  photo tags and "ask your documents" (Ollama), faces and photo search in Immich,
  and subtitles for films (whisper). When the PC is off the server does it by itself
  (slower) or waits.
- Helper 1.5: the phone can ask this PC's Steam to install a game you own.
- Everything stays on your home network. The firewall lets only your home network in.

Before you start
----------------
1. Connect the PC to the router with a NETWORK CABLE. Waking over Wi-Fi does not work.
2. BIOS (once): restart the PC, keep tapping Del (or F2) while it starts. Find and set:
     - "Wake on LAN" / "Power On By PCI-E" / "Resume by PCI-E Device": Enabled
     - "ErP Ready" / "EuP 2013" / "Deep Sleep": Disabled
   (On ASUS: Advanced > APM. On MSI: Settings > Advanced > Wake Up Event Setup.
    On Gigabyte: Settings > Platform Power. Then F10 to save.)
3. Up-to-date NVIDIA driver (GeForce app or nvidia.com).

Install
-------
1. Copy this whole folder to the PC (or run it from the USB pen).
2. Double-click  "Install Homelab PC helper.bat".  Windows asks "allow changes?" - say Yes.
3. It installs (or checks) these, one by one; just wait:
     - the helper (starts by itself every time you log in)
     - Wake-on-LAN settings of the network card, Fast Startup off
     - firewall rules (home network only)
     - Sunshine (game streaming)
     - Ollama + the AI models (several GB, takes a while)
     - Docker Desktop with two containers: Immich machine learning and whisper (both use the GPU)
   If Docker Desktop is new: restart the PC, open Docker Desktop once (accept, use WSL 2,
   tick "Start Docker Desktop when you sign in"), then double-click the installer AGAIN.
4. At the end it shows a 6-digit PAIRING CODE (also saved on the desktop as
   "Homelab pairing code.txt").
5. On the phone: Homelab app > Server > Gaming PC > Pair > type the code.
6. Sunshine, once: on the PC open https://localhost:47990 (the browser warns about the
   certificate - continue), choose a user name and password. Then in Moonlight on the
   phone add the PC and type the PIN Moonlight shows into that Sunshine page.

Only the power manager, no AI:  in PowerShell (as administrator):
    powershell -ExecutionPolicy Bypass -File install.ps1 -NoAI

Good to know
------------
- The helper starts when you LOG IN. If the PC was shut down (not asleep), log in once after
  it wakes, or let Windows log in by itself (Win+R, netplwiz, untick "users must enter a
  user name and password").
- Auto-sleep is OFF until you switch it on in the app (Gaming PC > Sleep when idle).
- A game the helper does not recognise? Add its program name (e.g. "mygame.exe") to "games"
  in C:\ProgramData\HomelabPCHelper\config.json.
- The helper's log: C:\ProgramData\HomelabPCHelper\helper.log
- New pairing code (the server forgot the PC):  "New pairing code.bat"
- Remove everything:  "Uninstall Homelab PC helper.bat"  (Ollama, Sunshine and Docker stay;
  remove them in Settings > Apps if you want).

Ports used (only from your home network): 8795 helper, 11434 Ollama, 8000 whisper,
3003 Immich machine learning; Sunshine uses its own (47984-48010).
