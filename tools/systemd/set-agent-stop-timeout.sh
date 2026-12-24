#!/usr/bin/env bash
# Owner-run only: shorten homelab-agent's systemd stop timeout to 15 s.
# This script does NOT modify the existing root-owned 0600 opencode.conf drop-in and does NOT restart the service.
# It adds a later, lexicographically sorted drop-in that only overrides TimeoutStopSec.
set -Eeuo pipefail

SERVICE="homelab-agent.service"
DROPIN_DIR="/etc/systemd/system/${SERVICE}.d"
DROPIN="${DROPIN_DIR}/zz-homelab-stop-timeout.conf"

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run with sudo: sudo bash $0" >&2
  exit 1
fi

command -v systemctl >/dev/null 2>&1 || { echo "systemctl not found" >&2; exit 1; }
install -d -m 0755 "${DROPIN_DIR}"

TS="$(date +%Y%m%d%H%M%S)"
BK="/var/backups/homelab-agent-stop-timeout-${TS}"
mkdir -p "${BK}"
if [[ -d "${DROPIN_DIR}" ]]; then
  cp -a "${DROPIN_DIR}"/. "${BK}"/ || true
fi

cat > "${DROPIN}" <<'EOF'
[Service]
TimeoutStopSec=15
EOF
chmod 0644 "${DROPIN}"

systemctl daemon-reload
ACTUAL="$(systemctl show -p TimeoutStopUSec --value "${SERVICE}" || true)"
case "${ACTUAL}" in
  15s|15000000us) ;;
  *) echo "Unexpected TimeoutStopUSec='${ACTUAL}'; rollback with: sudo rm -f ${DROPIN} && sudo systemctl daemon-reload" >&2; exit 1 ;;
esac

echo "OK: ${SERVICE} TimeoutStopUSec=${ACTUAL}"
echo "Backup of existing drop-ins: ${BK}"
echo "No restart was performed. Check /v1/media-normalize/status busy=false first; then run: sudo systemctl restart ${SERVICE}"
echo "Rollback: sudo rm -f ${DROPIN} && sudo systemctl daemon-reload"
