# Music that follows you from room to room — setup (task F2)

What you get: when you walk from the living room to the bedroom, the music moves to the speaker in that room.

## What to buy
- **One ESP32 per room** (any ESP32 dev board, ~5 €) plugged into a USB charger. They only listen for your phone's Bluetooth signal.
- Your phone (and watch if you like) - no purchase.

## 1. Flash ESPresense on each ESP32 (from the browser)
1. Open **https://espresense.com/firmware** in Chrome on a computer.
2. Plug the ESP32 into the computer with a USB cable, pick "ESPresense" > "Install", choose the board's serial port.
3. When it finishes, the board creates a Wi-Fi called *espresense-xxxx*. Join it from a phone, enter your home Wi-Fi name + password.
4. Open the board's page (the address it shows, or `http://espresense-xxxx.local`). Set **Room** = the room name (for example `living`, `bedroom`).
5. Under MQTT: **server** = `192.168.1.150`, **port** = `1883` (the Mosquitto container on the server; user/password are in `~/services/credentials.txt`).
6. Put the board in that room, away from metal, about 1.5-2 m high. Repeat per room.

## 2. Make the phone visible
- Install the **Home Assistant companion app** (if not already), open Settings > Companion app > Manage sensors > turn on **BLE Transmitter** (this makes the phone broadcast a steady Bluetooth ID that ESPresense can see).
- In Home Assistant: Settings > Devices > **MQTT** will show the ESPresense devices; add the integration **ESPresense** (or "Bermuda"/MQTT Room) and create a **room sensor** for your phone: `sensor.<phone>_room`.

## 3. Tell Homelab which speaker is in which room
Server > Speakers (the Surround screen) > **Rooms**: for each room name pick the speaker that plays there (TV soundbar, the ESP32 room node, or this phone).
The agent reads `sensor.<phone>_room` and, while music is playing, moves it (`surround_link.py`) a few seconds after the room has changed and stayed changed.

## 4. Test it
1. Play a song. 2. Walk to the other room and wait ~10 seconds. 3. It should continue there. If it doesn't: check the board's page shows your phone with a distance, check Home Assistant shows the room sensor changing, and that the room name matches exactly.

## Tips
- Room changes are debounced (10 s) so the music doesn't bounce between rooms at doorways.
- Turn it off any time in Assistant > "Music follows me" (Ask me = suggest only).
