"""Server-driven screens: the phone (and the web "More" page) draw these instead of one hand-written screen per feature.

A panel is plain data - a title and a list of blocks. Blocks never carry their own data or logic: they point at an
API route that already exists (`src`) and say how to show what it returns, so a feature added to the server shows up
on the phone without a new app. Templates are `{field}` or `{a.b}` (dotted); a list over a JSON object yields one row
per key (`{_key}`), over a plain list of strings one row per string (`{_item}`).

Blocks:
  text    {text}
  kv      {src, path?, rows: [[label, template], ...]}
  list    {src, path?, title, sub?, key?, empty?, actions: [action...], row_actions: [action...]}
  chart   {src, path?, y, label?}                  y = the key of a list of numbers in the answer (x axis = time, left to right)
  form    {title?, fields: [{k, label, kind?: text|number|password|bool, value?}], submit: action}
  button  {label, action}
action = {label, method?: GET|POST|DELETE, path, body?, confirm?, native?}; `native` is "copy" (put `text` on the
phone's clipboard) or "send_clipboard" (POST the phone's clipboard text to `path`). A row action fills templates in its
`path` only (never in `body`), so per-row routes carry what they act on in the path.

`place` says which screen of the app lists a panel: library | settings | server | tools (older apps ignore it).
`hidden` panels stay openable by id but are left out of the list (the owner asked for a shorter list).
"""

from __future__ import annotations

from typing import Any


def _a(label: str, path: str, body: dict[str, Any] | None = None, method: str = "POST", confirm: str = "", **kw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"label": label, "method": method, "path": path}
    if body is not None:
        out["body"] = body
    if confirm:
        out["confirm"] = confirm
    return {**out, **kw}


def _row_toggle(path: str, key: str = "on") -> list[dict[str, Any]]:
    return [_a("On", path, {key: True}), _a("Off", path, {key: False})]


# mgr = only a manager phone sees it (the routes behind it check again); perm = the account switch that unlocks it.
PANELS: list[dict[str, Any]] = [
    {"id": "lights", "title": "Lights and scenes", "sub": "Switch lamps, apply scenes", "perm": "home", "place": "tools", "blocks": [
        {"t": "list", "src": "/v1/home", "path": "scenes", "title": "Scene: {_item}", "empty": "No scenes yet",
         "row_actions": [_a("Apply", "/v1/home/scene/{_item}")]},
        {"t": "list", "src": "/v1/home", "path": "devices", "title": "{name}", "sub": "{room} - {type}", "empty": "No lights added yet",
         "row_actions": [_a("On", "/v1/home/{id}/set", {"on": True}), _a("Off", "/v1/home/{id}/set", {"on": False})]},
        {"t": "list", "src": "/v1/home", "path": "ha_scenes", "title": "{name}", "sub": "Home Assistant", "empty": "",
         "row_actions": [_a("Run", "/v1/home/ha/{id}/run")]},
    ]},
    {"id": "integrations", "title": "Integrations", "sub": "Jellyfin, AdGuard / Pi-hole, MQTT, Immich, qBittorrent, Paperless, Stacks", "mgr": True,
     "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/integrations", "path": "mqtt", "rows": [["MQTT connected", "{connected}"], ["MQTT error", "{error}"]]},
        {"t": "list", "src": "/v1/integrations", "path": "saved", "title": "{_key}", "sub": "{url}{host}", "empty": "Nothing set up yet",
         "row_actions": [_a("Remove", "/v1/integrations/{_key}", method="DELETE", confirm="Remove this integration?")]},
        {"t": "text", "text": "Quickest: on the server run  agent.py integrations-import ~/services/integrations.env"},
        {"t": "form", "title": "Jellyfin", "fields": [{"k": "url", "label": "Address"}, {"k": "api_key", "label": "API key", "kind": "password"}],
         "submit": _a("Save Jellyfin", "/v1/integrations/jellyfin")},
        {"t": "form", "title": "Pi-hole / AdGuard", "fields": [
            {"k": "url", "label": "Address"}, {"k": "flavor", "label": "pihole or adguard", "value": "adguard"},
            {"k": "user", "label": "User (AdGuard)"}, {"k": "password", "label": "Password / app password", "kind": "password"}],
         "submit": _a("Save DNS", "/v1/integrations/dns")},
        {"t": "form", "title": "Immich", "fields": [{"k": "url", "label": "Address, e.g. http://127.0.0.1:2283"},
                                                    {"k": "api_key", "label": "API key", "kind": "password"}],
         "submit": _a("Save Immich", "/v1/integrations/immich")},
        {"t": "form", "title": "qBittorrent", "fields": [{"k": "url", "label": "Address, e.g. http://127.0.0.1:8085"}, {"k": "user", "label": "User"},
                                                         {"k": "password", "label": "Password", "kind": "password"}],
         "submit": _a("Save qBittorrent", "/v1/integrations/qbittorrent")},
        {"t": "form", "title": "Paperless-ngx", "fields": [{"k": "url", "label": "Address, e.g. http://127.0.0.1:8000"},
                                                           {"k": "token", "label": "API token", "kind": "password"},
                                                           {"k": "inbox", "label": "Inbox folder on the server (optional)"}],
         "submit": _a("Save Paperless", "/v1/integrations/paperless")},
        {"t": "form", "title": "Stacks (book downloads)", "fields": [
            {"k": "url", "label": "Address, e.g. http://127.0.0.1:7788"}, {"k": "api_key", "label": "API key", "kind": "password"}],
         "submit": _a("Save Stacks", "/v1/integrations/stacks")},
        {"t": "form", "title": "MQTT broker", "fields": [
            {"k": "host", "label": "Host"}, {"k": "port", "label": "Port", "kind": "number", "value": "1883"},
            {"k": "user", "label": "User"}, {"k": "password", "label": "Password", "kind": "password"}, {"k": "tls", "label": "TLS", "kind": "bool"}],
         "submit": _a("Save MQTT", "/v1/integrations/mqtt")},
        {"t": "button", "label": "Scan Jellyfin library", "action": _a("Scan", "/v1/jellyfin/scan")},
    ]},
    {"id": "adblock", "title": "Ad blocking", "sub": "The phone ad blocker and AdGuard Home: numbers, switches, query log", "mgr": True,
     "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/manager/dns", "rows": [["Phone ad blocker on", "{enabled}"], ["Domains in its lists", "{domains}"],
                                                       ["Questions answered", "{queries}"], ["Blocked", "{blocked}"]]},
        {"t": "button", "label": "Phone ad blocker on", "action": _a("On", "/v1/manager/dns", {"enabled": True})},
        {"t": "button", "label": "Phone ad blocker off", "action": _a("Off", "/v1/manager/dns", {"enabled": False}, confirm="Turn the phone ad blocker off?")},
        {"t": "kv", "src": "/v1/adguard/status", "rows": [["AdGuard protection", "{protection}"], ["Paused for (ms)", "{paused_ms}"],
                                                          ["Safe search", "{safe_search}"], ["Parental control", "{parental}"],
                                                          ["Safe browsing", "{safe_browsing}"], ["Block lists", "{filter_lists}"],
                                                          ["Custom rules", "{custom_rules}"], ["Version", "{version}"]]},
        {"t": "kv", "src": "/v1/dns/stats", "rows": [["Queries (AdGuard)", "{queries}"], ["Blocked", "{blocked} ({percent}%)"], ["Clients", "{clients}"],
                                                     ["Average answer (ms)", "{cache.avg_ms}"]]},
        {"t": "chart", "src": "/v1/dns/stats", "y": "hourly", "label": "AdGuard queries per hour"},
        {"t": "button", "label": "Protection on", "action": _a("On", "/v1/adguard/protection", {"on": True})},
        {"t": "button", "label": "Pause 5 minutes", "action": _a("Pause", "/v1/adguard/protection", {"on": False, "minutes": 5})},
        {"t": "button", "label": "Pause 1 hour", "action": _a("Pause", "/v1/adguard/protection", {"on": False, "minutes": 60})},
        {"t": "button", "label": "Protection off", "action": _a("Off", "/v1/adguard/protection", {"on": False}, confirm="Turn AdGuard protection off until you turn it on?")},
        {"t": "button", "label": "Safe search on", "action": _a("On", "/v1/adguard/setting/safe_search", {"on": True})},
        {"t": "button", "label": "Safe search off", "action": _a("Off", "/v1/adguard/setting/safe_search", {"on": False})},
        {"t": "button", "label": "Parental control on", "action": _a("On", "/v1/adguard/setting/parental", {"on": True})},
        {"t": "button", "label": "Parental control off", "action": _a("Off", "/v1/adguard/setting/parental", {"on": False})},
        {"t": "button", "label": "Safe browsing on", "action": _a("On", "/v1/adguard/setting/safe_browsing", {"on": True})},
        {"t": "button", "label": "Safe browsing off", "action": _a("Off", "/v1/adguard/setting/safe_browsing", {"on": False})},
        {"t": "list", "src": "/v1/adguard/querylog?limit=40", "path": "entries", "title": "{domain}", "sub": "{client_name} {client} - {reason} - {time}",
         "empty": "No queries logged", "row_actions": [_a("Allow", "/v1/adguard/domain/{domain}/allow"), _a("Block", "/v1/adguard/domain/{domain}/block"),
                                                        _a("Clear", "/v1/adguard/domain/{domain}/clear")]},
        {"t": "list", "src": "/v1/adguard/querylog?limit=40&blocked=1", "path": "entries", "title": "Blocked: {domain}", "sub": "{client_name} {client} - {rule}",
         "empty": "Nothing blocked lately", "row_actions": [_a("Allow", "/v1/adguard/domain/{domain}/allow")]},
        {"t": "list", "src": "/v1/adguard/filters", "path": "lists", "title": "{name}", "sub": "on: {enabled} - {rules} rules - {updated}", "empty": "No block lists",
         "row_actions": [_a("On", "/v1/adguard/filters/{id}/on"), _a("Off", "/v1/adguard/filters/{id}/off"),
                         _a("Remove", "/v1/adguard/filters/{id}/remove", confirm="Remove this block list?")]},
        {"t": "button", "label": "Update block lists now", "action": _a("Update", "/v1/adguard/filters/update")},
        {"t": "form", "title": "Add a block list", "fields": [{"k": "url", "label": "List address (https://...)"}, {"k": "name", "label": "Name"}],
         "submit": _a("Add list", "/v1/adguard/filters")},
        {"t": "list", "src": "/v1/adguard/rules", "path": "items", "title": "{rule}", "empty": "No custom rules",
         "row_actions": [_a("Remove", "/v1/adguard/rules/{id}/remove", confirm="Remove this rule?")]},
        {"t": "form", "title": "Add a custom rule", "fields": [{"k": "rule", "label": "e.g. ||ads.example.com^  or  @@||good.example.com^"}],
         "submit": _a("Add rule", "/v1/adguard/rules")},
        {"t": "list", "src": "/v1/adguard/clients", "path": "auto", "title": "{name} {ip}", "sub": "seen by {source}", "empty": "No clients seen"},
    ]},
    {"id": "torrents", "title": "Downloads (torrents)", "sub": "qBittorrent: progress, speeds, seeding", "mgr": True, "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/torrents", "rows": [["Downloading", "{downloading}"], ["Seeding", "{seeding}"], ["Down (B/s)", "{transfer.dl_speed}"],
                                                    ["Up (B/s)", "{transfer.up_speed}"], ["Connection", "{transfer.connection}"], ["qBittorrent", "{version}"]]},
        {"t": "list", "src": "/v1/torrents", "path": "torrents", "title": "{name}", "sub": "{pct}% - {state} - down {dl_kib} KiB/s, up {up_kib} KiB/s - ratio {ratio} - {category}",
         "empty": "No torrents", "row_actions": [_a("Pause", "/v1/torrents/{hash}/pause"), _a("Resume", "/v1/torrents/{hash}/resume"),
                                                 _a("Recheck", "/v1/torrents/{hash}/recheck"),
                                                 _a("Remove", "/v1/torrents/{hash}/delete", {"files": False}, confirm="Remove this torrent (keep the files)?"),
                                                 _a("Delete files", "/v1/torrents/{hash}/delete", {"files": True}, confirm="Remove it AND delete its files?")]},
        {"t": "form", "title": "Add a torrent", "fields": [{"k": "magnet", "label": "Magnet link or .torrent address"},
                                                           {"k": "category", "label": "Category: movies, music, books (or empty)"}],
         "submit": _a("Add", "/v1/torrents/add")},
        {"t": "kv", "src": "/v1/torrents/settings", "rows": [["Seeding", "{seeding}"], ["Ratio limit", "{ratio_limit}"], ["Then", "{ratio_action}"],
                                                             ["Download limit (KiB/s, 0 = none)", "{dl_limit_kib}"], ["Upload limit (KiB/s)", "{up_limit_kib}"]]},
        {"t": "button", "label": "Stop seeding when done", "action": _a("Seeding off", "/v1/torrents/settings", {"seeding": False})},
        {"t": "button", "label": "Keep seeding", "action": _a("Seeding on", "/v1/torrents/settings", {"seeding": True})},
        {"t": "form", "title": "Speed limits", "fields": [{"k": "dl_limit_kib", "label": "Download KiB/s (0 = none)", "kind": "number"},
                                                          {"k": "up_limit_kib", "label": "Upload KiB/s (0 = none)", "kind": "number"}],
         "submit": _a("Save limits", "/v1/torrents/settings")},
        {"t": "list", "src": "/v1/torrents/categories", "path": "categories", "title": "{_key}", "sub": "saves to {save_path}", "empty": "No categories",
         "row_actions": [_a("Remove", "/v1/torrents/categories/{_key}", method="DELETE", confirm="Remove this category?")]},
        {"t": "button", "label": "Make movies / music / books categories", "action": _a("Make", "/v1/torrents/categories/defaults")},
        {"t": "kv", "src": "/v1/downloads/settings", "rows": [["Auto-sort finished downloads", "{enabled}"], ["Categories save to Downloads", "{categories_ok}"]]},
        {"t": "button", "label": "Auto-sort on", "action": _a("On", "/v1/downloads/settings", {"enabled": True})},
        {"t": "button", "label": "Auto-sort off", "action": _a("Off", "/v1/downloads/settings", {"enabled": False})},
        {"t": "button", "label": "Make categories save to Downloads", "action": _a("Set up", "/v1/downloads/setup", confirm="Point movies / music / books at Downloads/torrents?")},
        {"t": "list", "src": "/v1/downloads", "path": "items", "title": "{name}", "sub": "{state}: {kind} {dest}{why}", "empty": "Nothing filed yet",
         "row_actions": [_a("Movie", "/v1/downloads/{hash}/sort", {"kind": "movie"}), _a("Music", "/v1/downloads/{hash}/sort", {"kind": "music"}),
                         _a("Book", "/v1/downloads/{hash}/sort", {"kind": "book"}),
                         _a("Series", "/v1/downloads/{hash}/sort", {"kind": "series"})]},
        {"t": "text", "text": "Finished downloads are hard-linked into Movies / Music / Books / Videos/TV Shows with clean names (seeding goes on, nothing is moved or deleted). "
         "Anything the sorter is unsure about stays in Downloads and becomes an alert."},
    ]},
    {"id": "duplicates", "title": "Duplicate files", "sub": "Same files twice, look-alike photos", "mgr": True, "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/duplicates?limit=1", "rows": [["Scan", "{state.phase}"], ["Progress", "{state.done} / {state.todo}"],
                                                             ["Groups", "{total}"], ["Bytes in extra copies", "{wasted}"]]},
        {"t": "button", "label": "Scan for duplicates", "action": _a("Scan", "/v1/duplicates/scan", {})},
        {"t": "button", "label": "Stop the scan", "action": _a("Stop", "/v1/duplicates/stop")},
        {"t": "list", "src": "/v1/duplicates?limit=100", "path": "groups", "title": "{kind}: {count} copies of {size} bytes", "sub": "{wasted} bytes in the extra copies",
         "empty": "No duplicates found (run a scan)"},
        {"t": "text", "text": "Nothing is deleted by itself: pick copies in the Files tab to move them to the trash."},
    ]},
    {"id": "briefing", "title": "Morning briefing", "sub": "Weather, server, backups, downloads at 08:00", "mgr": True, "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/briefing/settings", "rows": [["On", "{enabled}"], ["Time", "{time}"], ["Time zone", "{tz}"], ["Place", "{lat}, {lon}"]]},
        {"t": "form", "title": "Settings", "fields": [{"k": "enabled", "label": "On", "kind": "bool", "value": "true"}, {"k": "time", "label": "Time (HH:MM)", "value": "08:00"},
                                                      {"k": "tz", "label": "Time zone", "value": "Europe/Lisbon"}, {"k": "lat", "label": "Latitude (empty = the phone's)"},
                                                      {"k": "lon", "label": "Longitude"}],
         "submit": _a("Save", "/v1/briefing/settings")},
        {"t": "kv", "src": "/v1/briefing/last", "rows": [["Last sent", "{day}"], ["", "{text}"]]},
        {"t": "button", "label": "Send one now", "action": _a("Send", "/v1/briefing/send")},
    ]},
    {"id": "subtitles", "title": "Subtitles", "sub": "Portuguese and English subtitles for the films", "mgr": True, "place": "library", "blocks": [
        {"t": "kv", "src": "/v1/subtitles/settings", "rows": [["Fetching on", "{enabled}"], ["OpenSubtitles account", "{opensubtitles}"]]},
        {"t": "button", "label": "Fetching on", "action": _a("On", "/v1/subtitles/settings", {"enabled": True})},
        {"t": "button", "label": "Fetching off", "action": _a("Off", "/v1/subtitles/settings", {"enabled": False})},
        {"t": "list", "src": "/v1/subtitles?missing=1", "path": "films", "title": "{title}", "sub": "has {has}, missing {missing} {error}",
         "empty": "Every film has Portuguese and English subtitles", "row_actions": [_a("Fetch now", "/v1/subtitles/{id}/fetch")]},
    ]},
    {"id": "services", "title": "Server apps", "sub": "AdGuard, Immich, Paperless, qBittorrent, Ollama: up or down", "mgr": True, "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/services", "rows": [["Answering", "{up} of {total}"]]},
        {"t": "list", "src": "/v1/services", "path": "services", "title": "{name}", "sub": "{state} - {url}", "empty": "No apps known"},
    ]},
    {"id": "people", "title": "People (Immich)", "sub": "Name the faces Immich found", "mgr": True, "place": "library", "blocks": [
        {"t": "kv", "src": "/v1/immich/status", "rows": [["Immich", "{version}"], ["People", "{people}"], ["Photos", "{photos}"], ["Videos", "{videos}"]]},
        {"t": "list", "src": "/v1/immich/people?size=200", "path": "people", "title": "{name}", "sub": "in {faces} photos - id {id}",
         "empty": "No people found yet (Immich is still looking at the photos?)",
         "row_actions": [_a("Copy id", "", native="copy", text="{id}"), _a("Hide", "/v1/immich/people/{id}/hide")]},
        {"t": "form", "title": "Name a person", "fields": [{"k": "id", "label": "Person id (from the list above)"}, {"k": "name", "label": "Name"}],
         "submit": _a("Save name", "/v1/immich/people/rename")},
        {"t": "form", "title": "Merge two people (same person twice)", "fields": [{"k": "into", "label": "Keep this person id"},
                                                                                  {"k": "id", "label": "Merge this person id into it"}],
         "submit": _a("Merge", "/v1/immich/people/merge", confirm="Merge these two people?")},
    ]},
    {"id": "documents", "title": "Documents", "sub": "Paperless: search inside every scanned document", "mgr": True, "place": "library", "blocks": [
        {"t": "kv", "src": "/v1/paperless/status", "rows": [["Documents", "{documents}"], ["Waiting to be read", "{pending}"]]},
        {"t": "kv", "src": "/v1/paperless/ai", "rows": [["AI", "{line}"]]},
        {"t": "form", "title": "Search", "fields": [{"k": "q", "label": "Words in the document"}],
         "submit": _a("Search", "/v1/paperless/search", method="GET", show={"path": "results", "title": "{title}", "sub": "{summary} {snippet}"})},
        {"t": "list", "src": "/v1/paperless/recent", "path": "results", "title": "{title}", "sub": "{summary}  (added {added})", "empty": "No documents yet",
         "row_actions": [_a("Summarize again", "/v1/paperless/doc/{id}/summarize")]},
        {"t": "button", "label": "Look for new documents now", "action": _a("Look for new documents now", "/v1/paperless/ai/run")},
        {"t": "text", "text": "Every document you add anywhere (phone sync, cloud, Downloads, share menu) goes into Paperless by itself, "
                              "and the AI writes a short summary of it."},
    ]},
    {"id": "ai", "title": "AI features", "sub": "Switch each local AI feature, pick where it runs", "mgr": True, "place": "settings", "blocks": [
        {"t": "text", "text": "Every feature is off until you switch it on. 'auto' uses the big PC when it answers, otherwise this server."},
        {"t": "list", "src": "/v1/ai/features", "path": "features", "title": "{label}", "sub": "{on} - runs on {where} {model}",
         "row_actions": [_a("On", "/v1/ai/features/{_key}", {"on": True}), _a("Off", "/v1/ai/features/{_key}", {"on": False}),
                         _a("Auto", "/v1/ai/features/{_key}", {"where": "auto"}), _a("PC", "/v1/ai/features/{_key}", {"where": "pc"}),
                         _a("Server", "/v1/ai/features/{_key}", {"where": "server"})]},
        {"t": "list", "src": "/v1/compute", "path": "nodes", "title": "{name}", "sub": "{url} - {role} - {state}", "empty": "No other machines added",
         "row_actions": [_a("Wake", "/v1/compute/nodes/{id}/wake"), _a("Remove", "/v1/compute/nodes/{id}", method="DELETE", confirm="Remove this machine?")]},
    ]},
    {"id": "history", "title": "History and trends", "sub": "Metrics, odd readings, drive forecast", "perm": "metrics", "place": "server", "blocks": [
        {"t": "chart", "src": "/v1/metrics/series?days=1&points=96", "y": "cpu", "label": "CPU % (24 h)"},
        {"t": "chart", "src": "/v1/metrics/series?days=1&points=96", "y": "mem", "label": "Memory % (24 h)"},
        {"t": "chart", "src": "/v1/metrics/series?days=7&points=168", "y": "temp", "label": "Temperature (7 days)"},
        {"t": "list", "src": "/v1/metrics/anomalies", "path": "anomalies", "title": "{what}", "sub": "now {now}, usually {usual}", "empty": "Nothing unusual"},
        {"t": "list", "src": "/v1/smart/forecast", "path": "findings", "title": "{x}", "empty": "No drive is getting worse"},
        {"t": "list", "src": "/v1/metrics/disks", "path": "forecast", "title": "{m}", "sub": "{now}% full, {per_day} %/day, full in {full_in_days} days", "empty": "No disk history yet"},
    ]},
    # 2026-12-09 (idea 20): who changed what, from which device (sec_watch.py); the chain line says if a line was removed
    {"id": "activity", "title": "Activity log", "sub": "Who changed what, from which device", "mgr": True, "place": "server", "blocks": [
        {"t": "list", "src": "/v1/audit?days=7", "path": "rows", "title": "{what}", "sub": "{when} · {by} · {s}", "empty": "Nothing changed this week"},
    ]},
    # 2026-12-09 (ideas 1/7/8/14/17): the background jobs and the loop watchdog
    {"id": "upkeep", "title": "Upkeep", "sub": "Disk-full warning, cache trims, dead torrents, library check", "mgr": True, "place": "server", "blocks": [
        {"t": "list", "src": "/v1/upkeep", "path": "loop.slow", "title": "Slow pass: {total} s", "sub": "mostly {step} ({step_s} s)", "empty": "Background checks run on time"},
        {"t": "list", "src": "/v1/upkeep", "path": "jobs.forecast.soon", "title": "{m} full in {days} days", "sub": "{now}% now", "empty": "No drive fills up within 14 days"},
        {"t": "list", "src": "/v1/upkeep", "path": "jobs.torrents.unmanaged", "title": "{name}", "sub": "no seeds for {days} days", "empty": "No dead torrents"},
        {"t": "list", "src": "/v1/upkeep", "path": "jobs.metadata.examples", "title": "{_item}", "sub": "no poster or description", "empty": "Every film and series has its artwork"},
    ]},
    {"id": "deps", "title": "What needs what", "sub": "Service dependencies and held alerts", "mgr": True, "hidden": True, "place": "tools", "blocks": [
        {"t": "list", "src": "/v1/deps", "path": "needs", "title": "{_key}", "sub": "needs: {_item}", "empty": "No dependencies known"},
        {"t": "list", "src": "/v1/deps", "path": "held", "title": "{x}", "sub": "held back: a service it needs is down", "empty": "No alerts held back"},
    ]},
    {"id": "sentinel", "title": "File health", "sub": "Bit-rot check and restore test", "mgr": True, "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/sentinel", "path": "status", "rows": [["Files checked", "{files}"], ["Problems", "{issues}"], ["Last check", "{last_audit}"]]},
        {"t": "list", "src": "/v1/sentinel", "path": "issues", "title": "{name}", "sub": "{folder}\n{detail}", "empty": "No damaged files found"},
        {"t": "button", "label": "Check files now", "action": _a("Check", "/v1/sentinel/audit", {})},
        {"t": "button", "label": "Clean all warnings", "action": _a("Clean", "/v1/sentinel/clean", {},
                                                                    confirm="Forget every current file-health warning? Files still on disk are re-checked on the next audit.")},
        {"t": "list", "src": "/v1/restore-sim", "path": "results", "title": "Restore test: {name}", "sub": "{summary}", "empty": "No restore test has run"},
        {"t": "button", "label": "Test a restore now", "action": _a("Test", "/v1/restore-sim/run", {})},
    ]},
    {"id": "clipboard", "title": "Clipboard", "sub": "Copy on one device, paste on another", "perm": "clipboard", "place": "settings", "blocks": [
        # 2026-12-07 (owner: "improve the clipboard function way more to be more useful"): a week of history that
        # survives restarts, type/paste to send, search, what each item is, and send one to WhatsApp.
        {"t": "button", "label": "Send this phone's clipboard", "action": _a("Send", "/v1/clip", native="send_clipboard")},
        {"t": "form", "title": "Type or paste something to send", "fields": [{"k": "text", "label": "Text, link, code…"}],
         "submit": _a("Send to all my devices", "/v1/clip")},
        {"t": "form", "title": "Find something you copied", "fields": [{"k": "q", "label": "Words"}],
         "submit": _a("Search", "/v1/clip/search", method="GET", show={"path": "items", "title": "{x}", "sub": "{src}"})},
        {"t": "list", "src": "/v1/clip", "path": "items", "title": "{x}", "sub": "{kind} · {src} · {ago}{pinned}",
         "empty": "Nothing copied in the last 7 days",
         "row_actions": [_a("Copy here", "", native="copy", text="{x}"), _a("Pin", "/v1/clip/{id}/pin", {"on": True}),
                         _a("Unpin", "/v1/clip/{id}/pin", {"on": False}),
                         _a("To WhatsApp", "/v1/clip/{id}/whatsapp", {}),
                         _a("Delete", "/v1/clip/{id}", method="DELETE")]},
        {"t": "button", "label": "Clear everything", "action": _a("Clear", "/v1/clip/clear", confirm="Clear the clipboard?")},
    ]},
    {"id": "memos", "title": "Voice memos", "sub": "Recorded notes, written out", "perm": "memos", "place": "library", "blocks": [
        {"t": "form", "title": "Search the memos", "fields": [{"k": "q", "label": "Words"}],
         "submit": _a("Search", "/v1/memos/search", method="GET", show={"path": "memos", "title": "{text}", "sub": "{state}"})},
        {"t": "list", "src": "/v1/memos", "path": "memos", "title": "{text}", "sub": "{state} {error}", "empty": "No memos yet",
         "row_actions": [_a("Retry", "/v1/memos/{id}/retry"), _a("Delete", "/v1/memos/{id}", method="DELETE", confirm="Delete this memo?")]},
    ]},
    {"id": "photos", "title": "Photo search", "sub": "By date, place or what is in them", "perm": "photos", "place": "library", "blocks": [
        {"t": "form", "title": "Search", "fields": [{"k": "q", "label": "Words"}, {"k": "start", "label": "From (YYYY-MM-DD)"}, {"k": "end", "label": "To"}],
         "submit": _a("Search", "/v1/photos/search", method="GET", show={"path": "photos", "title": "{name}", "sub": "{taken} {tags}",
                                                                   "image": "/v1/photos/{id}/thumb"})},
        {"t": "button", "label": "Rescan the photo folders", "action": _a("Rescan", "/v1/photos/scan")},
    ]},
    {"id": "security", "title": "Security events", "sub": "Duress sign-ins, cut web sessions, receive-link senders", "mgr": True, "place": "settings", "blocks": [
        {"t": "list", "src": "/v1/security/events", "path": "events", "title": "{x}", "sub": "{t}", "empty": "Nothing in the log"},
        {"t": "list", "src": "/v1/security/events", "path": "cut", "title": "{x}", "empty": "No web session was cut today"},
        {"t": "text", "text": "Duress passcode: set it per account from the Accounts screen. Senders of a receive link are listed on that link."},
    ]},
    {"id": "tunnel", "title": "Tunnel rules", "sub": "What may go through the free Cloudflare tunnel", "mgr": True, "place": "settings", "blocks": [
        {"t": "list", "src": "/v1/manager/tunnel-rules", "path": "kinds", "title": "{label}", "sub": "allowed: {allowed}", "empty": "No kinds",
         "row_actions": [_a("On", "/v1/manager/tunnel-rules/{id}/on"), _a("Off", "/v1/manager/tunnel-rules/{id}/off")]},
        {"t": "text", "text": "On = this kind may use the tunnel. Big files of an allowed kind pass; anything else big stops at 4 MB. Wi-Fi and Tailscale are never limited."},
    ]},
    {"id": "devices", "title": "Name devices", "sub": "Give each phone or watch a name of your own", "mgr": True, "place": "settings", "blocks": [
        {"t": "list", "src": "/v1/manager/state", "path": "seen", "title": "{name}", "sub": "{id} - calls itself {reported} - {role}", "empty": "No device has connected yet",
         # 2026-12-08 (owner: "make it easy to change names, just click on a name"): tap a device to rename it
         "row_tap": 0,
         "row_actions": [_a("Rename", "/v1/manager/devices/{id}/name", ask={"k": "name", "label": "Name, e.g. Mum's phone", "value": "{name}"}),
                         _a("Clear name", "/v1/manager/devices/{id}/name", {"name": ""})]},
        {"t": "text", "text": "Tap a device to give it a name of your own."},
    ]},
    {"id": "sandbox", "title": "Sandboxes", "sub": "Throw-away Linux containers (terminal on the web page)", "perm": "sandbox", "hidden": True, "place": "tools", "blocks": [
        {"t": "list", "src": "/v1/sandbox", "path": "sandboxes", "title": "{image}", "sub": "{id} - ends {expires}", "empty": "No sandbox running",
         "row_actions": [_a("Stop", "/v1/sandbox/{id}", method="DELETE", confirm="Stop this sandbox?")]},
        {"t": "text", "text": "Open the Sandbox page in the web UI for the terminal."},
    ]},
    {"id": "setup", "title": "Setup checklist", "sub": "Live pass/fail for what's configured so far", "mgr": True, "place": "settings", "blocks": [
        {"t": "text", "text": "Open the Setup page for the live checklist. Reachable at /ui/setup directly even before any phone is paired."},
    ]},
    {"id": "digest", "title": "Weekly digest", "sub": "Saves, backups and reading over the last 7 days", "mgr": True, "place": "server", "blocks": [
        {"t": "kv", "src": "/v1/digest/week", "rows": [
            ["Retro: active days", "{retro.active_days}"], ["Retro: saves synced", "{retro.saves_synced}"],
            ["Backups that ran", "{backups.ran_this_week}"], ["Backups overdue", "{backups.overdue}"],
            ["Reading: profiles active", "{books.profiles_active}"]]},
        {"t": "text", "text": "Screenshot tracking doesn't exist yet, so it's left out rather than shown as a fake zero."},
    ]},
    {"id": "retro", "title": "Retro handhelds", "sub": "ROM/BIOS library, save history, paired devices", "perm": "retro", "place": "library", "blocks": [
        {"t": "kv", "src": "/v1/retro/saves/latest", "rows": [
            ["Last save synced", "{slot}"], ["By device", "{updated_by_label}"], ["Version", "{version}"]]},
        {"t": "text", "text": "Open the Retro page to browse/upload the ROM and BIOS library, see or restore an earlier save, "
         "and list paired retro handhelds. Devices themselves also show up in Name devices above once they've synced."},
    ]},
    # ---- 2026-11-22 owner picks ("20 new features"); hidden from the Tools list, opened from their places in the app
    {"id": "memories", "title": "On this day", "sub": "Photos from today's date in earlier years", "mgr": True, "place": "library", "hidden": True, "blocks": [
        {"t": "gallery", "src": "/v1/memories", "path": "items", "title": "{name}", "image": "{image}", "caption": "{caption}"}]},
    {"id": "backupreport", "title": "Backup report", "sub": "Every backup plan, its last run and its restore test", "mgr": True, "place": "server", "hidden": True, "blocks": [
        {"t": "kv", "src": "/v1/reports/backups", "path": "summary", "rows": [["Verdict", "{verdict}"], ["Plans", "{plans}"], ["Verified", "{good}"]]},
        {"t": "list", "src": "/v1/reports/backups", "path": "items", "title": "{name} - {ok}", "sub": "{last} · {restore}", "empty": "No backup plans yet"}]},
    {"id": "accountstorage", "title": "Storage per account", "sub": "How much each account's cloud uses", "mgr": True, "place": "server", "hidden": True, "blocks": [
        {"t": "kv", "src": "/v1/reports/storage", "rows": [["All accounts", "{total}"]]},
        {"t": "list", "src": "/v1/reports/storage", "path": "items", "title": "{name}", "sub": "{line}", "empty": "No accounts"}]},
    {"id": "mediadupes", "title": "Duplicate films and music", "sub": "The same film or song twice, biggest waste first", "mgr": True, "place": "library", "hidden": True, "blocks": [
        {"t": "text", "text": "Films: same title and year. Music: same song name. Nothing is deleted from here - remove copies in Files."},
        {"t": "list", "src": "/v1/library/dupes?kind=movies", "path": "items", "title": "{name}", "sub": "{line}\n{files}", "empty": "No duplicate films"},
        {"t": "list", "src": "/v1/library/dupes?kind=music", "path": "items", "title": "{name}", "sub": "{line}\n{files}", "empty": "No duplicate songs"}]},
    {"id": "trips", "title": "Trip maps", "sub": "Keep the map of a place before you travel", "mgr": True, "place": "server", "hidden": True, "blocks": [
        {"t": "form", "title": "Keep an area", "fields": [{"k": "place", "label": "Place (e.g. Porto, Lisbon airport)"},
                                                         {"k": "km", "label": "Radius in km", "kind": "number", "value": "10"},
                                                         {"k": "zoom", "label": "Most detail (10-16)", "kind": "number", "value": "15"}],
         "submit": _a("Keep this map", "/v1/maps/prefetch")},
        {"t": "text", "text": "Kept maps are served by your server (home Wi-Fi or Tailscale) and never expire."},
        {"t": "list", "src": "/v1/maps/trips", "path": "items", "title": "{place}", "sub": "{line}", "empty": "No areas kept yet"}]},
    {"id": "dongle", "title": "T-Dongle", "sub": "The USB stick: hotspot, SD card, Wake-on-LAN relay", "mgr": True, "place": "server", "hidden": True, "blocks": [
        {"t": "kv", "src": "/v1/dongle", "rows": [["State", "{line}"], ["Address", "{ip}"], ["Firmware", "{firmware.on_dongle}"], ["Key", "{key}"]]},
        {"t": "text", "text": "First time: plug it in, join the Wi-Fi 'Homelab-Dongle-Setup' (password on its screen), open 192.168.4.1 and enter your home Wi-Fi and the key above. Files you put in ~/Dongle on the server go to its SD card."},
        {"t": "button", "label": "Find it on the network", "action": _a("Find", "/v1/dongle/find")},
        {"t": "button", "label": "Copy ~/Dongle to its SD card", "action": _a("Sync", "/v1/dongle/sync")},
        {"t": "form", "title": "Wake a computer through the dongle", "fields": [{"k": "mac", "label": "MAC address", "value": "aa:bb:cc:dd:ee:ff"}],
         "submit": _a("Wake", "/v1/dongle/command", {"kind": "wol"})},
        {"t": "button", "label": "Status light on", "action": _a("On", "/v1/dongle/command", {"kind": "led", "value": "on"})},
        {"t": "button", "label": "Status light off (dark)", "action": _a("Off", "/v1/dongle/command", {"kind": "led", "value": "off"})},
        {"t": "button", "label": "Update its firmware", "action": _a("Update", "/v1/dongle/command", {"kind": "update"}, confirm="Send the new firmware to the dongle?")},
        {"t": "button", "label": "New key", "action": _a("New key", "/v1/dongle/key", confirm="Make a new dongle key?")},
        # 2026-11-22: the USB key (firmware 1.2.0)
        {"t": "text", "text": "USB key: use Homelab on any computer through its own internet, with nothing installed. In Chrome or Edge open your Homelab address + /ui/key, connect the dongle over USB and type its PIN. The app runs from the dongle and the dongle locks everything it sends."},
        {"t": "form", "title": "Set up the USB key (dongle plugged in at home)", "fields": [{"k": "pin", "label": "PIN (4-32 letters or digits)", "kind": "password"}],
         "submit": _a("Set up", "/v1/dongle/usbkey", confirm="Give the dongle a new key and copy the app to it?")},
        {"t": "button", "label": "Switch the USB key off (also if the dongle is lost)", "action": _a("Switch off", "/v1/dongle/usbkey/remove", confirm="Switch the USB key off? It stops working at once.")},
        # 2026-11-22: the tunnel home (firmware 1.1.0)
        {"t": "text", "text": "Tunnel home: a computer or watch on the dongle's Wi-Fi reaches this server at 10.77.0.1, from anywhere. Away from home the dongle uses one of the networks below; hotspot devices get internet through it too."},
        {"t": "kv", "src": "/v1/dongle/vpn", "rows": [["Tunnel", "{line}"], ["Home address", "{host}"], ["Router", "{router}"], ["Using it", "{use}"]]},
        {"t": "button", "label": "Turn the tunnel on", "action": _a("Turn on", "/v1/dongle/vpn", {"on": True})},
        {"t": "button", "label": "Turn the tunnel off", "action": _a("Turn off", "/v1/dongle/vpn", {"on": False})},
        {"t": "button", "label": "New tunnel key", "action": _a("New key", "/v1/dongle/vpn", {"on": True, "new_key": True}, confirm="Give the dongle a new tunnel key? (at home only)")},
        {"t": "form", "title": "Home address (leave empty = automatic)", "fields": [{"k": "host", "label": "A name like home.example.com"}],
         "submit": _a("Save", "/v1/dongle/vpn", {"on": True})},
        {"t": "list", "src": "/v1/dongle/vpn", "path": "networks", "title": "{ssid}", "sub": "Away network", "empty": "No away networks yet",
         "row_actions": [_a("Remove", "/v1/dongle/networks/{slot}/remove", confirm="Remove this network?")]},
        {"t": "form", "title": "Add an away network (hotel, phone hotspot)", "fields": [{"k": "ssid", "label": "Wi-Fi name"}, {"k": "pass", "label": "Password", "kind": "password"}],
         "submit": _a("Add", "/v1/dongle/networks")}]},
]


# 2026-12-08: more panels from elsewhere (installed add-ons, routes_addons.py) - each a function returning panel dicts
EXTRA_SOURCES: list[Any] = []


def _all() -> list[dict[str, Any]]:
    out = list(PANELS)
    for src in EXTRA_SOURCES:
        try:
            out += src()
        except Exception:  # noqa: BLE001 - a broken add-on must not hide the built-in screens
            pass
    return out


def visible(manager: bool, perms: set[str] | None) -> list[dict[str, Any]]:
    """Panels this caller may open: a manager sees all; an account (`perms` = its switches) only those whose switch it has;
    `perms=None` = an owner device that is not a manager (everything except the manager-only panels)."""
    out = []
    for p in _all():
        if manager or (not p.get("mgr") and (perms is None or not p.get("perm") or p["perm"] in perms)):
            out.append(p)
    return out


def listing(manager: bool, perms: set[str] | None) -> list[dict[str, str]]:
    """The list the app shows: {id, title, sub} as before, plus `place` (older apps ignore it); hidden panels left out."""
    return [{"id": p["id"], "title": p["title"], "sub": p.get("sub", ""), "place": p.get("place", "tools")}
            for p in visible(manager, perms) if not p.get("hidden")]


def get(pid: str, manager: bool, perms: set[str] | None) -> dict[str, Any] | None:
    return next((p for p in visible(manager, perms) if p["id"] == pid), None)
