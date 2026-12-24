# Contributing

Thanks for helping! Small, focused pull requests are easiest to review.

## Layout

```
agent/     the server (Python 3.10+, FastAPI) + installers + tests
desktop/   desktop app (Python; edit page.tpl.html — page.html is generated, see below)
watch/     Wear OS app (Kotlin, Compose for Wear)
phone/     Android phone app (Kotlin, Material 3)
finder/    Watch Finder (location-only phone app)
pen/       portable USB client
tools/     release packaging
```

Inside `agent/`, each file is named after what it holds:

```
agent.py              the entry point: `python agent.py` runs the server, `agent.py <command>` a command
cli.py, cli_admin.py  the commands (`agent.py help`); cli_admin holds those that change the state files
homelab.bat/.sh       the numbered menu that runs those commands
server_config.py      config.toml and where the agent keeps its files (light: `pair`/`status` load only this)
host_monitor.py       what the PC is doing: stats, Docker, apps, jobs, disks, services, network, Steam...
ask_claude.py         Claude Code on this PC / the Claude-watch bridge
server_app.py         the FastAPI app and shared state: security, accounts, alerts, tunnel, web UI, the gate
routes_*.py           the API, one file per area: manager, cloud, modules, storage, ssh, terminal,
                      find_watch, app_updates, status, web_ui (`server_app.load_routes()` registers them)
secure.py ...         the building blocks the above use (encryption, accounts, cloud, media, ...)
```

A new route goes in the `routes_*.py` file of its area. Shared objects live in `server_app.py`; a value
that is replaced while the agent runs (e.g. `host_monitor.drive_guard`) is read as `module.name`, never
imported by name, so every file sees the new one.

## Run the tests

```bash
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r agent/requirements.txt httpx
cd agent && for t in test_*.py; do python "$t" || exit 1; done
cd ../pen && python test_pen.py && python test_integration.py   # integration test: Linux/macOS only
```

On Windows the agent runs as the "Homelab Agent" scheduled task: after changing agent code, restart
it with `restart.bat` (or `agent.py restart` as Administrator) — not `schtasks /End` + `/Run`, which can
leave an old copy running. Linux: `./restart.sh`. `agent.py status` says whether it answers.

Every `test_*.py` is a plain script (no pytest needed) and prints a pass line. CI runs them on
Ubuntu and Windows for every push and pull request, plus the installers themselves (`install-linux`,
`install-windows`).

The Android apps have JVM unit tests (the terminal emulator, the photo editor's crop, update checks,
encryption): `./gradlew :app:testReleaseUnitTest` in `phone/`, `watch/` or `finder/`.

Lint (CI fails on new findings):

```bash
pip install ruff==0.16.8 && ruff check .                        # Python; rules in ruff.toml
java -jar detekt-cli-1.23.8-all.jar --input phone/app/src,watch/app/src,finder/app/src \
     --config detekt.yml --build-upon-default-config --baseline detekt-baseline.xml   # Kotlin
```

`detekt-baseline.xml` lists the Kotlin findings that were there when lint was added; fix one and
remove its line, never add new ones to it.

## Build the Android apps

AGP 8.5, Kotlin 2.0, Gradle 8.9 → use **JDK 17 or 21** (Gradle 8.9 does not run on JDK 25) and
Android SDK 34. In `watch/`, `phone/` or `finder/`:

```bash
./gradlew :app:assembleRelease          # → app/build/outputs/apk/release/app-release.apk
```

Without a key the release build is signed with your debug key. To sign with your own key set
`HOMELAB_KEYSTORE`, `HOMELAB_KEYSTORE_PASSWORD`, `HOMELAB_KEY_ALIAS` (and `HOMELAB_KEY_PASSWORD` if it
differs). The phone app's release build is minified by R8; a library that loads classes by name
(like JSch) needs keep rules in `app/proguard-rules.pro`, so check `assembleRelease`, not just a debug
build. **Bump `versionCode`** in `app/build.gradle.kts` for every release — devices only take an
update with a higher versionCode, signed by the same key.

## Desktop page

`desktop/page.html` = `desktop/page.tpl.html` with the shared "Looks" `<style id="looks">…</script>`
block from `agent/webui_server.py` inserted before `</head>`. Edit the template, then regenerate it
with `python tools/make_desktop_page.py` so both stay identical (CI checks this with `--check`).

## Releasing

1. Bump `versionCode` + `versionName` in the three `app/build.gradle.kts` and add a `## <version>`
   section to `CHANGELOG.md` (the release notes are taken from it).
2. `git tag v<version> && git push origin v<version>`.

The **Release** workflow builds the three APKs, runs `tools/make_release.py` and publishes a GitHub
Release with `homelab-<v>.zip`, `homelab-desktop-<v>.zip`, the APKs, both PDF guides and `SHA256SUMS`.
`homelab-<v>.zip` also carries its own `SHA256SUMS` of every file inside it: a server only accepts a
phone-sent update whose files all match it. Bump `__version__` in `agent/version.py` too — the server
refuses to "update" to an older version.

Sign with your own key by adding these repository secrets (Settings → Secrets and variables →
Actions); without them the APKs are debug-signed and can't update an earlier install:

| Secret | Value |
|---|---|
| `HOMELAB_KEYSTORE_BASE64` | `base64 -w0 homelab-release.jks` |
| `HOMELAB_KEYSTORE_PASSWORD` | the keystore password |
| `HOMELAB_KEY_ALIAS` | the key alias |
| `HOMELAB_KEY_PASSWORD` | the key password (optional if it's the keystore password) |

Keep the keystore and its password backed up: Android only updates an app signed with the same key.

## Ground rules

- Security is enforced on the server; treat every client as hostile.
- Never commit secrets: `config.toml`, `*-token.txt`, `*.json` state, keystores (see `.gitignore`).
- Prefer permissive open-source libraries; add every new one to `CREDITS.md` with its licence.
- New agent modules must be added to `$AgentFiles` in `agent/install-windows.ps1` (the copy step and
  the self-check both use it).
