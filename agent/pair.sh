#!/usr/bin/env bash
# Prints five words that pair a watch with this server (valid 10 minutes).
cd "$(dirname "$0")" && exec "$HOME/.venvs/homelab-agent/bin/python" agent.py pair
