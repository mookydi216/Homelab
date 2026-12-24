# Room node (ESP32-S3 ears + speaker) - task F1 (UNTESTED skeleton)

Parts (about 12 EUR): ESP32-S3 dev board with PSRAM (N16R8), INMP441 I2S microphone, MAX98357A I2S amplifier + a 3 W speaker, USB power.

Wiring (matches `src/main.cpp`): INMP441 WS=GPIO4, SCK=GPIO5, SD=GPIO6, L/R->GND, VDD->3V3.
MAX98357A BCLK=GPIO15, LRC=GPIO16, DIN=GPIO7, VIN->5V, GAIN open.

Build: `pio run -t upload` (PlatformIO, `/fast/pio-docker` on the server has it). Edit `WIFI_*`, `HOMELAB_URL` and `DEVICE_KEY` (create the key with `POST /v1/assistant/devices`).
Today it records after you press BOOT; add ESP-SR WakeNet or microWakeWord in `wakeWordHeard()` for a spoken wake word.
The server turns the audio into text, asks the assistant (`/v1/assistant/ask`) and answers with Piper speech (container `wyoming-piper`).
Not yet done: the server side of `/lan/voice/audio` returning WAV audio - check `routes_home.py` and extend it first.
