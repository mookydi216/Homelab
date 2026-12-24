# Sending your rec-01 recordings to the homelab server

rec-01 (the keychain recorder in `kicad-projects/audioDB`) keeps clips on its microSD as IMA-ADPCM `.WAV`
files (encrypted when card encryption is on). The recorder has no Wi-Fi: a clip leaves it three ways -
over **BLE to the phone/watch app**, as a **USB drive** on a computer, or by pulling the **card**. The
homelab server accepts the files from the phone, a PC, or any script. Pick the route that suits you;
all of them end in the same place and none needs the recorder's firmware to change.

## What the server gives you

| Door | How it works | Best for |
|---|---|---|
| **Receive link** | a link you make once; a `PUT` of the file to it. No pairing, no login. | scripts, the rec-01 phone app, a PC |
| **Auto-sync** | the homelab phone app backs up chosen phone folders to your cloud | clips the rec-01 app saves on the phone |
| **Uploader account** | a web sign-in that can only send files | a second person or a tablet |

Every file sent through a receive link is virus-scanned and lands in the folder you chose (default
`Received/`). `.wav`, `.mp3`, `.flac`, `.m4a`, `.ogg` and `.opus` are "simple" types and arrive by
themselves. A `.r01` backup or `.bin` ring file is not, so it waits for your Approve on the phone or watch
(it shows the file name and type) - or decrypt it first, below.

## Route 1 - from the phone, through the homelab app (no code)

1. In the rec-01 app, save or export the clips to the phone (Downloads or a `rec01` folder).
2. In the homelab phone app: **Cloud -> Auto-sync**, choose that folder. New clips are copied to your cloud
   the next time the phone has Wi-Fi (or any data, if you allow it) and are scanned and counted as usual.

## Route 2 - a receive link and one script (PC or Raspberry Pi)

1. Web UI -> **Receive** -> **New receive link**. Folder `Recordings`, 30 days, a password if you like.
   Copy the link (it looks like `https://<your-tunnel>/s/<token>`).
2. Plug the rec-01 in as a USB drive (or put the card in a reader) and run, from the homelab repo:

   ```
   python tools/send_to_homelab.py <link> E:\REC --recursive
   ```

   Only new files are sent; it remembers what it already sent. For an **encrypted** card add your key
   from the app's key backup (copy `rec01_decrypt.py` beside the script; `pip install cryptography`):

   ```
   python tools/send_to_homelab.py <link> E:\REC --decrypt-key <64 hex chars>
   ```

3. Windows: put that line in a `.bat` and run it from Task Scheduler "when a USB device connects",
   or just double-click it after plugging the recorder in. (We do not auto-run anything from the stick.)

## Route 3 - built into the rec-01 Android app

The recorder's app already has the clip on the phone after a BLE fetch, so it can hand the file to the server
with one HTTPS request, no library and no pairing - a receive link is all it needs. Add the link in Settings
(store it like the other settings) and, after a clip is saved:

```kotlin
// android/core: after a clip file is saved
suspend fun sendToHomelab(link: String, file: File) = withContext(Dispatchers.IO) {
    val base = link.substringBefore("/s/").trimEnd('/')
    val token = link.substringAfter("/s/").trimEnd('/')
    val url = URL("$base/s/$token/up/" + Uri.encode(file.name))
    (url.openConnection() as HttpURLConnection).run {
        requestMethod = "PUT"; doOutput = true; setFixedLengthStreamingMode(file.length())
        file.inputStream().use { i -> outputStream.use { o -> i.copyTo(o) } }
        responseCode in 200..202   // 200 = filed, 202 = waiting for your Approve
    }
}
```

`200` means filed in your cloud, `202` means the server wants your OK first (shown on your phone/watch),
`422` means the virus scan refused it, `410` means the link ended. Use a link with a limit (`max files`) and
an expiry if the phone could be lost: revoke it from the Receive tab and a new one takes over.

## Route 4 - full integration later (optional)

If you want the recorder to appear as a tile (battery, last clip, "save now"), add it as a **module** in the
homelab (Manager -> Modules) pointing at a small bridge on the phone, or give the rec-01 phone app the
homelab pairing (five words) and use the cloud API. That is more work than a receive link and only worth it
for control, not for moving recordings.

## Notes

- **Privacy:** the link is a secret. Anyone with it can *send* you files, never read or list anything. Use a
  password and an expiry for links that leave your devices.
- **Size:** one file up to 512 MB per request through a link; clips are far smaller (~8 kB/s of audible
  audio).
- **Encryption:** the key never leaves your devices. Encrypted clips are still `.WAV` files, so they arrive
  by themselves; decrypt later with `rec01_decrypt.py`. Decrypt before sending (`--decrypt-key`) only if you
  want the server to hold plain, playable audio.
