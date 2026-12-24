#!/usr/bin/env bash
# Restarts the Homelab agent (the homelab-agent service) and waits until it answers again.
cd "$(dirname "$0")" && exec "$HOME/.venvs/homelab-agent/bin/python" agent.py restart
