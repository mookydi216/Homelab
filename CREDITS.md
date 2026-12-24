# Credits — open-source software used

Policy: prefer permissive licences (MIT/Apache/BSD); copyleft (GPL/AGPL/MPL) is called out below.
Tools we run as **separate programs** (ClamAV, smartmontools, cloudflared, RustDesk, FFmpeg, restic) keep their own
licence and do **not** impose it on this project's code — only a library we *import/link* would.
Everything here is free to use. Last updated: 2026-10-12.

## In use now

### Server agent (`agent/`)
| Component | Licence | How we use it | Notes |
|---|---|---|---|
| Python standard library | PSF (permissive) | zipfile, hashlib (scrypt), hmac, asyncio, pathlib… | — |
| cryptography | Apache-2.0 / BSD-3 | AEAD channel, Ed25519 (pen), Scrypt | permissive |
| FastAPI | MIT | HTTP API | permissive |
| Starlette | BSD-3 | ASGI underpinnings | permissive |
| Uvicorn | BSD-3 | ASGI server | permissive |
| psutil | BSD-3 | system stats | permissive |
| Pillow | MIT-CMU (HPND) | photo info, thumbnails, non-destructive edits | permissive |
| pillow-heif (+ libheif) | BSD-3 (+ LGPL-3.0 libheif, bundled in the wheel) | iPhone/Android HEIC photos | libheif is LGPL, dynamically loaded — fine for use |
| NumPy | BSD-3 | photo stacking (alignment, mean/median) | permissive |
| claude-agent-sdk | MIT | "Ask Claude" | permissive |
| OpenSSH (Windows capability / openssh-server) | BSD-style | SSH access, set up on request | run as a separate program |
| ClamAV (`clamscan`/`clamdscan`) | **GPL-2.0** | optional virus scan of new files | run as a separate binary; optional (safe no-op if absent) |
| smartmontools (`smartctl`) | **GPL-2.0** | SMART drive health | run as a separate binary |
| UnifiedPush Android connector (`org.unifiedpush.android:connector`) + Tink | Apache-2.0 | push alerts without Google (phone) | library |
| restic (optional) | BSD-2-Clause | backups | run as a separate binary |
| FFmpeg (`ffmpeg`, `ffprobe`; optional) | **LGPL-2.1+ / GPL-2.0+** (the gyan.dev and distro builds are GPL) | video thumbnails and converting | run as a separate binary, never linked |
| cloudflared | Apache-2.0 | away-from-home tunnel | permissive |
| Sunshine (Windows installer, optional) | **GPL-3.0** | game streaming host | separate program |

### Watch app (`watch/`) and phone app (`phone/`)
| Component | Licence | Notes |
|---|---|---|
| Kotlin | Apache-2.0 | permissive |
| AndroidX / Jetpack Compose / Wear Compose | Apache-2.0 | permissive |
| kotlinx.coroutines | Apache-2.0 | permissive |
| AndroidX WebKit, WorkManager, Navigation, Wear Tiles/ProtoLayout | Apache-2.0 | permissive |
| OkHttp 4.12 | Apache-2.0 | phone/finder HTTP with the secure-DNS fallback |
| JSch 0.2.20 (`com.github.mwiede:jsch`) | BSD-3-Clause (bundled JZlib: BSD-3; jBCrypt: ISC) | phone Terminal: SSH client through the agent's relay |
| org.json | Public-domain-style (JSON licence) | JSON on the JVM (tests) |
| play-services-location (Google) | Google Play Services ToS | fused location on the watch (find-my-watch); Google-proprietary client lib |
| Leaflet 1.9.4 | BSD-2-Clause | map in the phone, Watch Finder and desktop app (bundled in the apps) |
| OpenTopoMap tiles | **CC-BY-SA 3.0** (style) + ODbL / SRTM data | topographic map; attribution shown on the map |
| OpenStreetMap tiles | **ODbL** (data) + CC-BY-SA (cartography) | fallback tiles; light personal use per the OSM tile policy |

### Desktop app (`desktop/`)
| Component | Licence | Notes |
|---|---|---|
| Python standard library + cryptography | PSF / Apache-2.0 | the app's local server and encrypted channel |
| Leaflet 1.9.4 | BSD-2-Clause | bundled in `static/` |
| Moonlight (if installed) | **GPL-3.0** | opened as a separate program |

### Remote desktop
| Component | Licence | Notes |
|---|---|---|
| RustDesk | **AGPL-3.0** | used for PC remote access; run as a separate app (not linked) — flagged for awareness |
| QEMU (pen, optional) | **GPL-2.0** | the pen's Linux VM; separate program fetched by `fetch-tools.ps1` |
| Moonlight (pen, optional) | **GPL-3.0** | game streaming client; separate program |
| Python embeddable runtime (pen) | PSF | self-contained Python on the stick |

## Planned (not yet integrated) — decide at adoption
| Need | Candidate | Licence |
|---|---|---|
| Folder compression | zstd / 7-Zip | BSD-3 / LGPL |
| File sync engine (clients) | Syncthing / rclone | MPL-2.0 / MIT |
| Image ops / convert | ImageMagick | ImageMagick (Apache-2.0-style) |
| Photo stacking | enfuse / Hugin / Siril | **GPL** |
| Document/format conversion | LibreOffice / pandoc | MPL-2.0 / **GPL-2.0** |
| EXIF metadata | ExifTool | Artistic / GPL (Perl terms) |
| Dual-drive mirror / RAID | mdadm / btrfs | **GPL-2.0** (kernel/userland tools, run separately) |

> When any planned item is adopted, move it to "in use", confirm the exact licence, and — if it is
> GPL/AGPL and would be **linked/imported** rather than run as a separate program — raise it first.
