#!/usr/bin/env bash
# Double-click (macOS) to set up this Mac as your Homelab server.
cd "$(dirname "$0")"
exec python3 setup-server.py
