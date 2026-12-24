"""Alerts swiped away on a phone: hidden for every device until the problem goes away.

A dismissed id stays hidden only while that alert is still active; the moment it is no longer raised the id is
forgotten, so if the same problem comes back later it alerts (and pushes) again. Dismissing never touches the push or
email/Telegram path: those look at every active alert (server_app.active_alerts), so a NEW alert id always gets its
first push. Kept in dismissed-alerts.json beside config.toml.
"""

from __future__ import annotations

import os
import threading
from typing import Any, Iterable

import jsonfile

# Alerts about who may get in (approvals, blocked devices, duress, cut sessions, frozen drives, Claude asking for an
# OK): only a manager device may hide them.
MANAGER_ONLY = ("access:", "blk:", "duress:", "session:", "freeze:", "claude:", "chat:")


def manager_only(alert_id: str) -> bool:
    return alert_id.startswith(MANAGER_ONLY)


class Dismissed:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.ids: set[str] = {str(x) for x in (jsonfile.load(path, {}) or {}).get("ids", []) if isinstance(x, str)}

    def _save(self) -> None:
        try:
            jsonfile.save(self.path, {"ids": sorted(self.ids)}, private=False)
        except OSError:
            pass

    def dismiss(self, alert_id: str, active: Iterable[str]) -> bool:
        """Hide one active alert; False when no such alert is active now (nothing to hide)."""
        if alert_id not in set(active):
            return False
        with self._lock:
            if alert_id not in self.ids:
                self.ids.add(alert_id)
                self._save()
        return True

    def restore(self, only: str = "") -> int:
        """Shows the hidden alerts again, or just the one named."""
        with self._lock:
            back = self.ids & {only} if only else set(self.ids)
            n = len(back)
            if n:
                self.ids -= back
                self._save()
        return n

    def prune(self, active: Iterable[str]) -> None:
        """Forget dismissed ids whose alert is gone (call with the full active set every monitor tick)."""
        keep = self.ids & set(active)
        if keep != self.ids:
            with self._lock:
                self.ids &= keep
                self._save()

    def visible(self, alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [a for a in alerts if a.get("id") not in self.ids]

    def hidden(self, alerts: list[dict[str, Any]]) -> int:
        return sum(1 for a in alerts if a.get("id") in self.ids)
