# QuickPanel — dArkOS handheld quick-settings overlay (2026-12-22, owner)

Target: R36H (RK3326) on dArkOS (ArkOS fork). Light, instant, opens over ES / RetroArch / PortMaster games.
Distribution: pushed through the existing retro-sync setup (retro/pushed), updates like the rest of the handheld.
Hooks into the Homelab retro app / retro-sync-client for server actions (sync, status, downloads).

## Trigger
- Default chord: **Start + X**.
- Remappable inside the panel to ANY combo, up to a 3-key chord.

## Display approach (honest constraint)
No compositor on these boards; the running app owns the screen. So: a background daemon listens for the
chord, FREEZES the foreground app on its exact frame (SIGSTOP), draws a fast fullscreen SDL panel, then
resumes (SIGCONT) on close — returns to the same frame mid-game. (On-device, check if a true DRM overlay
plane is possible on this panel; if so, offer a see-through variant.)

## Features (numbered — owner references these)
Core:
1. Brightness
2. Sound mode + volume (+ mute / mono / headphone-only)
3. Wi-Fi networks (scan, connect)
4. Bluetooth earbuds (connect/switch)
5. Shader switch (wired to the on-device shader scripts)
6. Jump to console settings
Extras (owner accepted all):
7. Battery %, clock, time-left estimate in the header
8. Performance mode: quiet / balanced / performance (CPU gov + TDP)
9. One-tap reconnect: last Wi-Fi + last earbuds; show BT codec + audio-delay nudge
10. In-game RetroArch tools: save/load state, fast-forward, screenshot, clean Exit game
11. Sleep / screen-off
12. Restart EmulationStation
13. Gamma/color preset (panel washout), separate from shaders
14. Airplane mode (kill radios to save battery)
15. Button-combo cheat-sheet page
16. Homelab tie-in: "Sync saves now" + PortMaster/download status (via retro-sync-client); access server
New (owner, elastic power):
17. Elastic power / AUTO-FPS: set a target FPS; panel underclocks/undervolts to the LOWEST power that still
    hits it, per game. Plus a manual "reduced / underclock" mode for light games to save battery.
18. Server access from the panel (browse/sync/status) — part of the Homelab retro app.

## Build gating
Needs on-device inspection first (display stack fbdev vs DRM/KMS, /dev/input chord capture, ArkOS setting
scripts for brightness/volume/wifi/bt, shader script location, governor/TDP knobs). Owner is enabling SSH
(Remote Services) on the R36H. See [[retro-handhelds]] for access.

## Owner additions 2026-12-23 (look: Steam quick access panel, preview 2; not approved yet)
- Icon rail: notifications, Homelab, Game, Quick Settings, Performance, Help, Plugins (like Decky, with a store and own scripts).
- The Homelab icon is hidden by default. Opening the panel looks for a server on the Wi-Fi (at most once a minute, port 8791, /lan/hello); it shows while one is there, and always once the console is connected (typed 8-digit code on that page).
- Hold a stick (or the d-pad) left/right to move a slider such as volume; the longer it is held, the faster it moves.
  Same up/down through the lists.
- D-pad alone is enough: left goes to the icon rail, up/down there changes the page, right goes back in. L1/R1 stay as a shortcut.
- Performance overlay over any game, like SteamOS. FPS = frame rate. MORE = watts, fps, time left until the battery is empty.
  ALL = also the heat of every sensor, clock, battery %, CPU, GPU and memory use and speed, and the watts of each part if readable.
- Animations: the panel slides in from the right; the highlight glides to the line or icon under it; pages slide when changed.
- Owner 2026-12-23: "Don't stop until everything I requested is done": build it now; test on the R36H when it is on.

## Every console dArkOS builds for (2026-12-23)
RK3326 (kernel 4.4): RG351MP / R36S / R36H, G350, A10 Mini, A10 Mini V4 (screen upside down), RGB10 (320x480, on its side).
RK3566 (kernel 5.10): RG353M, RG353V/VS, RG503, RGB20 Pro, RGB30, RK2023, Miniloong Pocket 1 (720x960, on its side).
- Layer: all three kernels set CONFIG_DRM_IGNORE_IOTCL_PERMIT, so another program may show one. RK3566 cluster layers refuse normal pictures: scr_probe tries each.
- Buttons: from es_input.cfg (right everywhere). RetroArch's pad files are wrong for A (GO-Super Gamepad) and Start (RGB10).
- Volume: "Master" when ~/.asoundrc has softvol (RK3566), else "Playback". Earbuds: BlueALSA (dArkOS) or PulseAudio (spin-offs).
- HDMI: the TV is used and never turned; a change of screen restarts the panel by itself.
`test_consoles.c` plays all of them (needs a dArkOS checkout for its real files). Real hardware is still to be tried.
