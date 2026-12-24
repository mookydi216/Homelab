#!/bin/sh
# Installs Node.js + Claude Code entirely onto an SD card (or any writable folder you point it at)
# - no root, no rpm-ostree, no system package manager. Nothing is written outside the one folder
# you give it, which matters here specifically because the device's internal OS partition is
# already out of free space - this avoids that partition completely.
#
# Usage:
#   sh install-claude-code.sh /run/media/deck/CARD
#   (or wherever your SD card is actually mounted - check with: df -h)
#
# NOT verified against real Armada OS / ARM hardware - there is no way to run or test this script
# against your actual device from here. It is built from Node.js's own official download layout and
# Claude Code's own published npm install method, reviewed carefully, but not executed. Whatever it
# gets wrong, the error messages below should at least say which step failed and why.
#
# After this finishes: run it with
#   sh /path/to/sdcard/claude-code/claude.sh
# First run asks you to sign in (opens a link - this device has Firefox) or set ANTHROPIC_API_KEY
# first if you'd rather use an API key. Either way, THIS becomes a new, separate Claude Code session
# running on the device itself - it does not connect back to this conversation, but it has real
# shell access to find out what's actually eating the internal partition's space.
set -eu
log() { echo "==> $*"; }
die() { echo "!!  $*" >&2; exit 1; }

TARGET="${1:-}"
[ -n "$TARGET" ] || die "usage: sh install-claude-code.sh /path/to/sdcard"
[ -d "$TARGET" ] || die "not a folder: $TARGET"
[ -w "$TARGET" ] || die "not writable: $TARGET (check you pointed this at the SD card, not a read-only mount)"

BASE="$TARGET/claude-code"
NODE_DIR="$BASE/node"
mkdir -p "$BASE"

# ---------------------------------------------------------------------------- 1. a portable Node.js
ARCH="$(uname -m)"
case "$ARCH" in
    aarch64|arm64) NODE_ARCH=arm64 ;;
    x86_64|amd64)  NODE_ARCH=x64 ;;
    *) die "unrecognized CPU architecture '$ARCH' - Node.js may not publish a prebuilt build for this" ;;
esac
log "CPU architecture: $ARCH -> Node.js linux-$NODE_ARCH"

NODE_VERSION=22.23.4   # Claude Code needs Node >=22 - checked against nodejs.org's own release index
NODE_TARBALL="node-v${NODE_VERSION}-linux-${NODE_ARCH}.tar.xz"
NODE_URL="https://nodejs.org/dist/v${NODE_VERSION}/${NODE_TARBALL}"

if [ -x "$NODE_DIR/bin/node" ]; then
    log "Node.js already present at $NODE_DIR - skipping download"
else
    log "downloading Node.js $NODE_VERSION ($NODE_TARBALL)..."
    TMP="$BASE/$NODE_TARBALL"
    if command -v curl >/dev/null 2>&1; then
        curl -fL --progress-bar -o "$TMP" "$NODE_URL" || die "download failed - check network, or that $NODE_URL still exists (Node.js drops old versions eventually)"
    elif command -v wget >/dev/null 2>&1; then
        wget -O "$TMP" "$NODE_URL" || die "download failed - check network, or that $NODE_URL still exists"
    else
        die "neither curl nor wget is on this device - install one, or download $NODE_URL by hand to $TMP"
    fi
    log "extracting..."
    mkdir -p "$NODE_DIR"
    tar -xJf "$TMP" -C "$NODE_DIR" --strip-components=1 || die "extracting the Node.js tarball failed"
    rm -f "$TMP"
fi

export PATH="$NODE_DIR/bin:$PATH"
"$NODE_DIR/bin/node" -v >/dev/null 2>&1 || die "node didn't run - this device's CPU/kernel may not be compatible with the downloaded build"
log "node: $("$NODE_DIR/bin/node" -v)"
log "npm:  $("$NODE_DIR/bin/npm" -v)"

# ---------------------------------------------------------------------------- 2. Claude Code, installed into the SAME SD card folder
NPM_GLOBAL="$BASE/npm-global"
mkdir -p "$NPM_GLOBAL"
"$NODE_DIR/bin/npm" config set prefix "$NPM_GLOBAL"

log "installing Claude Code (downloads from npm - needs network)..."
"$NODE_DIR/bin/npm" install -g @anthropic-ai/claude-code || die "npm install failed - see the error above for why"

CLAUDE_BIN="$NPM_GLOBAL/bin/claude"
[ -x "$CLAUDE_BIN" ] || die "npm said it installed, but $CLAUDE_BIN isn't there - something about this platform may not be supported"

# ---------------------------------------------------------------------------- 3. a launcher that always finds this SD-card install
LAUNCHER="$BASE/claude.sh"
cat > "$LAUNCHER" <<EOF
#!/bin/sh
export PATH="$NODE_DIR/bin:$NPM_GLOBAL/bin:\$PATH"
exec "$CLAUDE_BIN" "\$@"
EOF
chmod +x "$LAUNCHER"

echo
log "done. Installed entirely under: $BASE"
log "Run it with:  sh \"$LAUNCHER\""
echo
log "First run signs you in - either:"
log "  sh \"$LAUNCHER\"                    (opens a login link - this device has Firefox)"
log "or, to use an API key instead of signing in:"
log "  export ANTHROPIC_API_KEY=sk-ant-..."
log "  sh \"$LAUNCHER\""
