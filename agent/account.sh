#!/usr/bin/env bash
# Add or change accounts (each one gets its own private cloud and photo library).
cd "$(dirname "$0")" && exec "$HOME/.venvs/homelab-agent/bin/python" agent.py account
