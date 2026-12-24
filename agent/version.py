"""The agent's version. `server_update.py` reads it from a new release (as text, never by importing
it) to refuse an older one, and the agent reports it to the apps and `agent.py status`."""

__version__ = "2.5.3"
# 2026-12-19: what the phone app may count on. Raise it together with Overview.NEEDS_API (Model.kt) when a page needs something new;
# APP_MIN = the oldest phone app (version code) that still works with this server.
API_LEVEL = 1
APP_MIN = 170
# Where new versions come from ("name/project" on github.com). The phone app can set another one.
GITHUB_REPO = "mookydi216/Homelab"
