# Choosing where photos (and an account's files) are stored on the PC

By default each account's cloud lives in `<cloud_root>/<account>` and the phone's auto-sync fills `Phone/<phone>/...` inside it.
A **manager phone** can now point an account at any drive and folder on the PC, and choose how new photos are filed.

## In the app
Command / Manager -> **Accounts** -> pick an account -> **Where files are kept**.
1. **Now** shows the current folder, how much is in it and the free space on its drive.
2. **Choose another drive or folder...** lists the PC's drives (letters with free space on Windows, mounts on Linux), then folders; you can make a new one.
3. **Use this folder** runs the checks: it exists or can be created, the agent can write there, enough space is free (at least 5 GB stays free, plus what a move needs), it is not a system folder, not a drive root, not a network path, not the agent's own data, not another account's folder, and has no `..`. Red lines block it; yellow ones (removable or network drive, low space) are warnings.
4. Choose what happens to the files already there: **Keep where they are** (default; they stay in the old folder, which the app no longer shows - the phone uploads its photos again to the new one) or **Move them here** (a background job with a progress bar; stop it any time - what moved is in the new folder, the rest is still in the old one).
5. **New photos are filed as**: *By phone* (the original `Phone/<phone>/<its folders>`), *By phone, year* or *By phone, year, month*. Only photos synced from now on are affected; a photo already uploaded is not sent again because of a layout change. The phone's name is in every layout so two phones with the same `IMG_0001.jpg` never overwrite each other.
**Back to the default folder** undoes it (again keep or move).

In the year layouts a screenshot is filed under `Phone/<phone>/Screenshots/<year>/...` so the gallery's **Screenshots** filter still finds it (the filter works from the path).

## What changes on the server
* `sync-dest.json` (next to `config.toml`) holds the choice per account; the cloud store uses that folder as the account's root, so the gallery, quota, trash, albums, shares, search, backups (`cloud:<account>`) and the free-space check all follow it. A move flips the folder only when it has finished.
* Deleting an account **with its files** never deletes a folder you chose (the reply says where it was left); the choice is forgotten.
* An account's own phone can read only `GET /v1/sync/dest` -> `{layout, custom}`; the folder path is private to managers.

## API (manager devices; the web UI and desktop app are refused, like other manager settings)
| | |
|---|---|
| `GET /v1/manager/storage/volumes` | drives / mounts with free space |
| `GET /v1/manager/storage/browse?path=` | sub-folders of a path (no files, hidden or system folders) |
| `POST /v1/manager/storage/mkdir` `{parent, name}` | make one folder |
| `GET /v1/manager/sync-dest?profile=` | current folder, layout, free space, size |
| `POST /v1/manager/sync-dest/check` `{profile, path, existing}` | validate without changing anything |
| `POST /v1/manager/sync-dest` `{profile, path?, layout?, existing: keep|move}` | apply; `move` returns `{job}` |
| `DELETE /v1/manager/sync-dest?profile=&existing=` | back to the default folder |
| `GET /v1/manager/sync-dest/jobs/{id}`, `POST .../cancel` | progress `{state, files, done, current, result}` / stop |
| `GET /v1/sync/dest` | (account session) filing layout |

## Notes and limits
* The destination is the account's *whole* cloud root (its photos live inside it), not a second folder next to it: that is what keeps every existing feature working.
* While a move runs keep the phone's auto-sync paused (the mover does a last sweep for files that arrive meanwhile, but it is not a lock).
* A drive that is unplugged or a network drive that is down makes sync fail until it is back (the phone retries).
* Config `config.toml` `[photos] folders = [...]` (extra folders to *index*) is unchanged and independent.
