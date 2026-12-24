# Security policy

Homelab Watch gives remote control over a real computer, so security reports are very welcome.

## Reporting a vulnerability

Please **don't open a public issue** for a security problem. Use GitHub's
**Security → Report a vulnerability** (private advisory) on this repository instead, with:

- what an attacker can do, and from where (same Wi-Fi, through the tunnel, a paired device…),
- the steps or a minimal proof of concept,
- the version (`CHANGELOG.md`) and the server OS.

You'll get an answer within a week. Fixes are released as a new version and credited in the
changelog unless you'd rather stay anonymous.

## Supported versions

Only the latest release gets security fixes.

## How it is meant to be secure (so you know what counts as a bug)

- Every request between a device and the server is end-to-end encrypted (AES-256-GCM, key derived
  from the pairing); the token never travels over the network. Plain HTTP from another LAN device is
  refused for the web UI.
- **Pairing words** come only from the PC itself (`agent.py pair` / `/local/pairing`, refused from the
  Wi-Fi and through the tunnel) or from a **manager phone/watch** (`POST /v1/manager/pairing/words`,
  inside the encrypted channel only; refused for non-managers, the web UI, desktop app, pen and
  Watch Finder). They are single use, valid 10 minutes, never written to a log, and never sent to the
  new device, which derives its key from them. Showing them is written to the security log.
- Each device has its own key; with `security_enforce = true` the shared pairing token is refused
  over the network.
- The web UI, desktop app and pen only work after an **Approve on a manager phone or watch**, and can
  never approve themselves or make themselves managers.
- A web UI session signed in to a **cloud account** (not the web password) can only reach that account's
  cloud, media, albums and shared tiles (an allowlist in `webui_server.py`); the agent attaches a profile
  session for the account itself, so its permissions are checked by the same routes as on a phone. The
  account's password is never sent (HMAC proof over a one-time challenge), and an unknown name gets the
  same kind of answer as a real one. `web_accounts = false` in config.toml turns this off.
- Secret files on the server are readable only by the service account / administrators.
- On the **phone**, the server keys, the photo-sync key and the SSH private key are stored sealed with
  AES-256-GCM under a key that lives in the Android Keystore and can't be copied out; app backups are off.
- Lockdown mode cuts everyone off except managers; the master code lifts it.
- **Push (UnifiedPush)** at `/push` is public on purpose (a distributor app listens there), like the web
  UI: nobody but the agent can publish (POST/PUT are refused), topics are random names chosen by the
  phone's push app, and a message only says "something changed". An endpoint on another push server is
  only used over https to a public address, so a paired device can't make the agent reach into the LAN.
- **Alert rules** are managers-only. The SMTP password and Telegram bot token are kept in `alerts.json`
  (readable by the agent's account only), never sent back to a phone and masked in error messages.
- **Module secrets** stay on the PC: a Home Assistant token is never sent to any device (managers see
  `•••`); phones and watches get only names and states, and can switch only the entities a manager put
  on the tile (accounts also need the `actions` permission).
- **Shared albums** are checked on every request: only the owner and the accounts they added get in (anyone
  else gets the same 404 as for an album that doesn't exist), paths can't leave the album's folder (no
  `..`, hidden names or links), members never learn the folder's path, and contributors can only add new
  files (never overwrite or delete); additions count against the owner's storage limit.
- **Share links** at `/s/<token>` are public on purpose, for people without an account. The token is
  random (144 bits); a link reaches only the one file or folder its account shared (no `..`, hidden files,
  symbolic links or the trash), stops at its expiry (30 days at most) or download limit, and dies with its
  account. A password is kept only as a salted PBKDF2 hash; after it the browser holds a cookie that is an
  HMAC of the link (HttpOnly, SameSite=Strict, Secure through the tunnel). Ten wrong passwords per address
  lock that address out for 10 minutes, and each address is limited to 120 requests a minute. Uploads (only
  when allowed) never overwrite, count against the storage limit and are virus-scanned if ClamAV is
  installed. Pages carry a strict content-security policy, `noindex` and no referrer. Accounts revoke their
  own links; managers see and revoke everyone's.
- **Backups** are managed by manager devices only. Repository passwords and storage keys stay in
  `backup-plans.json` on the PC (readable by the agent's account only) and are never sent to a phone; a
  restore only ever writes into an account's cloud (`Restored <date>/`), never over files on the PC.
- **Logs in the app** (`GET /v1/manager/logs`) are for manager phones/watches only; before any line
  leaves the PC the agent masks its own keys and tokens, master control codes, Cloudflare tokens,
  `Bearer …`, `password=`/`token=` values and other long random keys.
- **Guessing is stopped per device:** 5 wrong account passwords or 3 wrong master control codes block
  that device id (423, even with the right password) until a manager unblocks it
  (`POST /v1/manager/devices/{id}/unblock`) or `agent.py unblock` is run on the PC. The count lives in
  `security.json`, so a restart doesn't reset it; blocks are written to the security log and raise an
  alert. Lifting lockdown on the PC (`agent.py lockdown lift`) never depends on it.
- The phone's **SSH terminal** is a byte relay from the encrypted channel to `127.0.0.1` on the PC's
  SSH port only, for manager phones/watches only (never the web UI, desktop app or pen); SSH itself
  still checks the phone's own key and the account. Port 22 is never opened to the internet.
- **Restart agent** (`POST /v1/agent/restart`) is open to paired devices like the power buttons; it
  restarts only the agent and is written to the security log.
- **App updates sent from a phone** are accepted only from manager devices, only for the three Homelab
  package names, only if newer than the version on offer, and only if signed with the same certificate as
  the current one — so a published update can't replace the apps with someone else's build.
- The PC's own passwords: the **web UI** password is stored only as a salted PBKDF2 key
  (`web-password.json`), the **pen** password as a salted scrypt key, the **master code** as a scrypt
  hash. Managers can set the web UI and pen passwords from the phone (inside the encrypted channel,
  logged in the security log); a new password signs out the browsers / pens using the old one. A new
  master code can only be made on the PC.
- **Server updates** sent from a phone are accepted only from manager devices, only as a release zip
  whose every file matches the `SHA256SUMS` inside it (no extra files, no links, no paths outside its
  folder), and only for the same or a newer version. Only program files are replaced (never
  `config.toml`, keys, `*.json` state or data); bundled APKs signed with a different key than the ones
  on offer are not published. A version that doesn't start is rolled back.
- Accounts (profiles) are managed only from manager devices or the PC's command line; their passwords
  are stored as PBKDF2 hashes and logins are challenge-response.

Known limits: a stolen, unlocked manager phone can approve sign-ins; anyone with administrator rights on
the server PC can read its secrets; a free quick tunnel uses a random but public address.
