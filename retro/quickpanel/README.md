# Quick panel for dArkOS

![The panel over a game](docs/quick.png)

A menu you can open anywhere on a dArkOS handheld, also in the middle of a game. Press Start + X and it slides in from the right. Change the brightness, the Wi-Fi network or your earbuds, press it again and keep playing.

Made for [dArkOS](https://github.com/christianhaitian/dArkOS), which continues the older [ArkOS](https://github.com/christianhaitian/arkos/wiki). Both are by christianhaitian. If your console doesn't have it yet, start there. For R36S consoles and their clones there is also [dArkOSRE](https://github.com/southoz/dArkOSRE-R36), a version of dArkOS made for them.

The installer accepts 64 bit consoles with the old ArkOS too, but I haven't tried that, and ArkOS gets no more updates.

It is written for and used on an R36H. Screen sizes and buttons of the other dArkOS consoles were only simulated on a PC, so if something looks wrong on yours, open an issue and say which console it is.

## Installing

Download `install-quick-panel.sh` from the [latest release](../../releases/latest) and put it in the `tools` folder of your SD card. Turn on Wi-Fi, then run it from Options > Tools. The menu restarts once and that's it.

If the console has no internet, put `quickpanel-dArkOS.zip` next to the script and it will use that.

Or over ssh:

    curl -fL https://github.com/mookydi216/darkos-quick-panel/releases/latest/download/install-quick-panel.sh | sudo bash

## What's in it

Brightness, volume, sound output, Wi-Fi, Bluetooth, night mode, airplane mode, and shutdown, restart and sleep without going through three menus.

![Performance page](docs/perf.png)

The performance page can limit the frame rate, the power use, and the CPU and GPU speed. "Auto power" looks for the lowest speeds that still hold your frame limit, which helps the battery a lot with older systems. There is also a small bar with fps, watts, temperature and time left that stays on top of the game.

![Save states](docs/saves.png)

In RetroArch games you get the save states with their pictures, shaders and cheats.

![Wi-Fi power](docs/wifi.png)

Wi-Fi and Bluetooth switch off after five minutes without a connection. You can also lower the Wi-Fi strength, let it sleep between data, or turn it off while you play. Not every Wi-Fi chip listens to the strength setting; the page shows what the chip really uses.

The rest: battery use per game, a warning when the battery is low, saving the last 30 seconds as a clip (no sound), themes, bigger text, and plugins. [PLUGINS.md](PLUGINS.md) explains how to write one.

The games in the screenshots don't exist, they were drawn for this page.

## Buttons

Up and down move, left goes to the page icons, L1/R1 change the page, A selects and B goes back. You can pick another button combination under Quick Settings > Open buttons. If you pick one that doesn't work, open the panel from Options > Tools > Quick Panel and change it back.

## Updating and removing

The panel looks here for a new version once a day and installs it. You can turn that off, or check by hand, under Panel settings > Updates.

To remove it:

    sudo sh /home/ark/quickpanel/install.sh remove

What the installer touches: it adds a systemd service, preloads a small library into games for the frame limit, and turns off "Select starts the screensaver" in the menu, because that got in the way. If you use Select + X for the panel, the same shortcut in RetroArch, PPSSPP and Mupen64Plus is turned off. Removing the panel puts all of this back.

## Building

On a 64 bit Debian console with `libdrm-dev` and `gcc-arm-linux-gnueabihf` installed, run `make`. `sh release.sh build /some/folder` makes the release files.

There is also a full menu that comes with this panel: [Homelab Home](https://github.com/mookydi216/darkos-homelab-home).

MIT license. Uses [stb](https://github.com/nothings/stb) and the Roboto font.
