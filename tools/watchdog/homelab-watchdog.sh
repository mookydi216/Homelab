#!/usr/bin/env bash
# Homelab watchdog: keep the server agent and the OpenCode coding agent alive.
#
# Runs from a user systemd timer every 30 seconds. It checks the REAL health endpoints, not just
# systemd state, because a wedged service can stay "active" while /v1/* stops answering. The
# Homelab agent is a system service, so the restart uses the passwordless sudo rule the installer
# adds for `systemctl restart *.service`. OpenCode is a user service and is restarted directly.
#
# A healthy restart takes ~70 s (and OpenCode's port wrapper can take >3 min), while a manual
# restart looks "down" for a few seconds. Neither is a crash. Wait through startup grace, require
# consecutive failed health checks, and enforce a cooldown before another watchdog restart.
set -u

AGENT_UNIT="homelab-agent.service"
HEALTH="http://127.0.0.1:8791/lan/hello"
OPENCODE_HEALTH="http://127.0.0.1:4097/health"
STATE_DIR="$HOME/.local/state"
LOG="$STATE_DIR/homelab-watchdog.log"
AGENT_COOLDOWN_FILE="$STATE_DIR/homelab-watchdog.agent-last-restart"

START_GRACE_SEC=180
OPENCODE_START_GRACE_SEC=300
CHECK_GAP_SEC=5
FAILS_NEEDED=3
AGENT_RESTART_COOLDOWN_SEC=120
OPENCODE_RESTART_COOLDOWN_SEC=180
VERIFY_PASSES=22          # 44 s at 2 s per pass; both services checked on every pass.

mkdir -p "$STATE_DIR"
# three lines every 30 s: start a new log at 5 MB, keep one old one
[ "$(stat -c %s "$LOG" 2>/dev/null || echo 0)" -gt 5000000 ] && mv -f "$LOG" "$LOG.1"

log() { printf '%s %s\n' "$(date -Is)" "$*" >> "$LOG"; printf '%s\n' "$*"; }

now_sec() { date +%s; }

read_number_file() {
    local value
    value="$(cat "$1" 2>/dev/null || echo 0)"
    case "$value" in ''|*[!0-9]*) value=0 ;; esac
    printf '%s' "$value"
}

too_soon() {
    local file="$1" cooldown="$2" last
    last="$(read_number_file "$file")"
    [ "$last" -gt 0 ] || return 1
    [ $(( $(now_sec) - last )) -lt "$cooldown" ]
}

mark_restart() { now_sec > "$1"; }

# Both take the unit, and --user for a user service.
unit_state() {
    systemctl show -p ActiveState --value "$@" 2>/dev/null || echo unknown
}
unit_age_sec() {
    local started_us now_us
    started_us="$(systemctl show -p ActiveEnterTimestampMonotonic --value "$@" 2>/dev/null || echo 0)"
    case "$started_us" in ''|*[!0-9]*) started_us=0 ;; esac
    now_us="$(awk '{printf "%.0f", $1 * 1000000}' /proc/uptime 2>/dev/null || echo 0)"
    if [ "$started_us" -le 0 ] || [ "$now_us" -le "$started_us" ]; then
        echo 999999
    else
        echo $(( (now_us - started_us) / 1000000 ))
    fi
}

agent_ok() { curl -fsS -m 8 -o /dev/null "$HEALTH"; }

start_agent_restart() {
    if too_soon "$AGENT_COOLDOWN_FILE" "$AGENT_RESTART_COOLDOWN_SEC"; then
        log "agent restart skipped - watchdog cooldown still active"
        return 1
    fi
    mark_restart "$AGENT_COOLDOWN_FILE"
    # 2026-12-08 (owner: "auto fix on error, start Claude Code to fix it"): the third restart in a row without the agent
    # coming back healthy hands the problem to Claude Code (tmux "claude-fix", at most once every 6 h)
    local streak; streak=$(( $(read_number_file "$STATE_DIR/homelab-watchdog.agent-streak") + 1 ))
    printf '%s\n' "$streak" > "$STATE_DIR/homelab-watchdog.agent-streak"
    if [ "$streak" -ge 3 ] && command -v fix-with-claude >/dev/null 2>&1; then
        log "agent restarted $streak times in a row without recovering - starting Claude Code (tmux claude-fix)"
        fix-with-claude --auto "The Homelab agent was restarted $streak times in a row by the watchdog and does not come back healthy." >> "$LOG" 2>&1
    fi
    if sudo -n systemctl restart "$AGENT_UNIT" >> "$LOG" 2>&1; then
        log "agent restart requested"
        return 0
    fi
    log "agent restart FAILED - check the sudoers rule from agent/install.sh"
    return 1
}

agent_wait=0
opencode_wait=0

# --- Homelab agent ---------------------------------------------------------------------------
state="$(unit_state "$AGENT_UNIT")"; age="$(unit_age_sec "$AGENT_UNIT")"
if [ "$state" != "active" ] && [ "$state" != "activating" ] && [ "$state" != "deactivating" ]; then
    log "agent state=$state, up ${age}s - restarting $AGENT_UNIT"
    start_agent_restart && agent_wait=1
elif [ "$state" = "activating" ] || [ "$state" = "deactivating" ] || [ "$age" -lt "$START_GRACE_SEC" ]; then
    log "agent state=$state, up ${age}s - startup/restart in progress, not restarting it"
else
    failed=0
    for _ in $(seq 1 "$FAILS_NEEDED"); do
        if agent_ok; then failed=0; break; fi
        failed=$((failed + 1))
        [ "$failed" -lt "$FAILS_NEEDED" ] && sleep "$CHECK_GAP_SEC"
    done
    if [ "$failed" -eq 0 ]; then
        log "agent ok"
        printf '0\n' > "$STATE_DIR/homelab-watchdog.agent-streak"
    else
        log "agent failed $failed health checks - restarting $AGENT_UNIT"
        start_agent_restart && agent_wait=1
    fi
fi

# --- OpenCode servers -------------------------------------------------------------------------
# 2026-11-29: opencode-4096 (the one the app's OpenCode / Local AI agent buttons use) hung with its port open
# and nothing watched it - only 4097 was checked. Both are watched now. 4096 needs a password, so any HTTP
# answer within 8 s counts as alive there; the failure seen was no answer at all.
opencode_ok() {   # $1 = health URL, $2 = "any" to accept any HTTP status
    if [ "${2:-}" = any ]; then
        local code; code="$(curl -s -m 8 -o /dev/null -w '%{http_code}' "$1" 2>/dev/null || true)"
        [ -n "$code" ] && [ "$code" != "000" ]
    else
        curl -fsS -m 8 -o /dev/null "$1"
    fi
}
OC_WAIT_UNITS=""
check_opencode() {   # $1 unit, $2 health URL, $3 any|strict
    local unit="$1" url="$2" mode="$3" tag fails_file cool_file state age fails
    tag="${unit%.service}"
    fails_file="$STATE_DIR/homelab-watchdog.$tag-fails"
    cool_file="$STATE_DIR/homelab-watchdog.$tag-last-restart"
    state="$(unit_state --user "$unit")"
    [ "$state" = "inactive" ] && ! systemctl --user is-enabled -q "$unit" 2>/dev/null && return 0   # not in use here
    age="$(unit_age_sec --user "$unit")"
    if [ "$state" != "active" ] && [ "$state" != "activating" ] && [ "$state" != "deactivating" ]; then
        log "$tag state=$state, up ${age}s - restarting $unit"
    elif [ "$state" = "activating" ] || [ "$state" = "deactivating" ] || [ "$age" -lt "$OPENCODE_START_GRACE_SEC" ]; then
        log "$tag state=$state, up ${age}s - startup/restart in progress, not restarting it"
        printf '0\n' > "$fails_file"; return 0
    elif opencode_ok "$url" "$mode"; then
        printf '0\n' > "$fails_file"; log "$tag ok"; return 0
    else
        fails=$(( $(read_number_file "$fails_file") + 1 ))
        printf '%s\n' "$fails" > "$fails_file"
        if [ "$fails" -lt "$FAILS_NEEDED" ]; then log "$tag health check failed ($fails/$FAILS_NEEDED)"; return 0; fi
        log "$tag failed $fails health checks - restarting $unit"
    fi
    if too_soon "$cool_file" "$OPENCODE_RESTART_COOLDOWN_SEC"; then log "$tag restart skipped - cooldown"; return 0; fi
    mark_restart "$cool_file"; printf '0\n' > "$fails_file"
    if systemctl --user restart "$unit" >> "$LOG" 2>&1; then
        log "$tag restart requested"; OC_WAIT_UNITS="$OC_WAIT_UNITS $unit|$url|$mode"; opencode_wait=1
    else
        log "$tag restart FAILED"
    fi
}
check_opencode opencode-4097.service "$OPENCODE_HEALTH" strict
check_opencode opencode-4096.service "http://127.0.0.1:4096/" any

# Check both services during one bounded verification window so a slow agent recovery cannot hide
# an OpenCode outage. This also keeps the 30 s timer cadence predictable after failures.
if [ "$agent_wait" -eq 1 ] || [ "$opencode_wait" -eq 1 ]; then
    for _ in $(seq 1 "$VERIFY_PASSES"); do
        sleep 2
        if [ "$agent_wait" -eq 1 ] && agent_ok; then
            log "agent healthy again"
            agent_wait=0
        fi
        if [ "$opencode_wait" -eq 1 ]; then
            pending=""
            for item in $OC_WAIT_UNITS; do
                IFS='|' read -r u url mode <<< "$item"
                if opencode_ok "$url" "$mode"; then log "${u%.service} healthy again"; else pending="$pending $item"; fi
            done
            OC_WAIT_UNITS="$pending"; [ -z "$OC_WAIT_UNITS" ] && opencode_wait=0
        fi
        [ "$agent_wait" -eq 0 ] && [ "$opencode_wait" -eq 0 ] && break
    done
    [ "$agent_wait" -eq 1 ] && log "agent still not answering after bounded verification"
    [ "$opencode_wait" -eq 1 ] && log "opencode still not answering after bounded verification"
fi
